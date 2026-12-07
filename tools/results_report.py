#!/usr/bin/env python3
"""Results-first report format for every Mini report (Rodney t1710u, Nov 29 2026). No AI.

Rodney: "I want to manage this organization through results, not activity." Every daily and weekly
report leads with outcomes and puts ticket/PR/verification counts in a secondary Operations section.

  results_report.py weekly --items reports/weekly-results-YYYYMMDD.json [--out reports/weekly-results-YYYYMMDD.md]
  results_report.py check  --items FILE        # validate items only, print downgrades

Order (fixed):
  1. Top 5 accomplishments, ranked by impact, each with: what, before -> now, why it matters, evidence, remaining
  2. Products shipped or meaningfully advanced
  3. Revenue generated and customer opportunities advanced
  4. Employment opportunities advanced
  5. Important capabilities gained
  6. Important failures and unresolved constraints (incl. "many tasks, no outcome" lines)
  7. Binding constraints by objective (metric, constraint, what was done, waits on Rodney)
  8. Next 3 highest-value outcomes being pursued
  9. Operations (secondary): ticket and PR counts, agent utilization, verification stats
  Daily (layout="daily") only, five headings in this order, existing sections renamed/reordered:
  1. What actually changed (Top 5, capabilities, built, Operations including verify/hours)
  2. Opportunities created (revenue, employment, relationships)
  3. What reached users (products, per-product status, content)
  4. What remains blocked (failures, binding constraints)
  5. What we're doing next (next 3 outcomes)
  Weekly output is unchanged. Empty daily headings print "None recorded today".
  Added t1718u (Nov 29 2026, "the report was thin"): relationships and content sections, a per-product status
  block under Products, a "Built but not yet in users' hands" section for code merged / staged work (never
  counted), and per-workstream lines (verified tickets -> what they produced) in Operations.
  results_report.py cluster --since 2026-11-23 --until 2026-11-30 [--out F]  # workstreams + PR rollup

Rules enforced in code (validate()):
  - label must be one of LABELS. Anything else, or a scheduled/drafted item, becomes "staged" (never a result).
  - "application submitted" needs a receipt (Gmail message id or ATS confirmation id). Otherwise staged.
  - "feature deployed" / "product released" need a passing live check (URL + 2xx/3xx status). Otherwise they
    drop to "code merged" (if a PR is cited) or "staged". "product released" also needs a store/public URL.
  - "revenue collected" needs amount > 0 and a payment source (Stripe id, receipt). Otherwise staged.
  - "opportunity advanced" needs a named counterparty and evidence.
  - the word "shipped" is only allowed on deployed/released items.
  - staged items never enter the Top 5.
  - a lane with >= NO_OUTCOME_MIN finished tasks and zero counted outcomes gets an explicit failure line.
  - length caps keep the outcome part readable in about 3 minutes (RESULTS_WORD_CAP).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

Q = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")

LABELS = ("revenue collected", "product released", "feature deployed", "application submitted",
          "opportunity advanced", "code merged")
STAGED = "staged"  # scheduled, drafted, queued or unverified: shown, never counted as a result
CAPABILITY = "capability gained"  # internal system capability; never a product or revenue claim
PUBLISHED = "content published"  # live post/page with a public URL; reach is reported, never revenue
ALL_LABELS = LABELS + (STAGED, CAPABILITY, PUBLISHED)
DEFAULT_IMPACT = {"revenue collected": 100, "product released": 80, "application submitted": 60,
                  "opportunity advanced": 55, "feature deployed": 50, CAPABILITY: 30, PUBLISHED: 20, "code merged": 10, STAGED: 0}
FIELDS = ("what", "before", "now", "why", "evidence", "remaining")
SECTIONS = ("products", "revenue", "employment", "relationships", "content", "capabilities")
NOT_IN_HANDS = ("code merged", STAGED)  # built or staged work: shown in BUILT_HEADING, never counted
BUILT_HEADING = "BUILT BUT NOT YET IN USERS' HANDS (merged or staged; not counted as outcomes)"
PRODUCT_REPOS = ("Safe", "SafeDose", "vouch", "ScreenHawk", "Phantom", "example-owner-site", "safe-dose-landing-page")
# ticket-name clusters for per-workstream detail (first match wins). No AI; Mini ledgers only.
WORKSTREAMS = (("Jobs: applications", r"apply|ats-"), ("Jobs: prep, sourcing, recruiters", r"job|recruit|interview|resume|hiring"),
               ("Money: research and scouting", r"econ-(?:scout|decline|research)|acquisition-research|buyer-harvest|scout"),
               ("Money: proposals and outreach", r"proposal|pitch|rfp|docomomo|onuia|aluseg|offer|outreach|follow-?up|cold"),
               ("Money: other", r"econ|cash|stripe|lead|demand|opp"),
               ("Product: Vouch", r"vouch"), ("Product: SafeDose", r"safedose|safe-dose"), ("Product: Phantom", r"phantom"),
               ("Product: ScreenHawk", r"screenhawk"), ("Product: Safe iOS", r"\bsafe-|safe6|-safe-"),
               ("Product: other repos and site", r"templetoss|seenclearly|dwyw|reddit|tiktok|portfolio|site|github|fix-pr|pr-"),
               ("Content", r"content|post|newsletter|patreon|thread|x-reply"), ("Handoffs (Instinct, Dots)", r"handoff"),
               ("Mini ops and system", r"topup|oploop|retry|missing|pipeline|holiday|expand|leave|followon|optional|board|guard|disk|watchdog|monitor|pm-"))
NO_OUTCOME_MIN = 50
RESULTS_WORD_CAP = 1950       # weekly: top 5 + 7 result sections + built + per-product + binding constraints; ~3-minute scan (t1718u, bumped t1725u for the constraints section)
DAILY_WORD_CAP = 960          # t1725u: room for Binding constraints by objective; Operations stays after the cap
SECTION_MAX = 6
TOP_N = 5
NEXT_N = 3
NEXT_ITEM_CHARS = 700         # next items carry the full 72 h meeting list
BULLET_CHARS = 320
RECEIPT_RX = re.compile(r"\b[0-9a-f]{16}\b|message[_-]?id|confirmation (?:id|number)|ats receipt", re.I)
PR_RX = re.compile(r"github\.com/[^/\s]+/[^/\s]+/pull/\d+|\bPR #?\d+|#\d{2,}", re.I)
SCHEDULED_RX = re.compile(r"\b(scheduled|set to send|will send|queued|drafted|draft|awaiting|pending approval)\b", re.I)


def _s(v) -> str:
    if isinstance(v, (list, tuple)):
        return "; ".join(str(x) for x in v if x)
    return "" if v is None else str(v).strip()


def live_check(url: str, timeout: float = 15.0, opener=None) -> dict:
    """GET a URL; ok when the final status is 2xx/3xx. Returns {url, status, ok, checked_at}."""
    opener = opener or urllib.request.urlopen
    out = {"url": url, "status": 0, "ok": False, "checked_at": dt.datetime.now().astimezone().isoformat(timespec="minutes")}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (results_report live check)"})
        with opener(req, timeout=timeout) as r:
            out["status"] = getattr(r, "status", 200)
            body = r.read(400_000).decode("utf-8", "replace")
            m = re.search(r"Version</div><div[^>]*>([0-9][0-9.]*)", body)
            if m:
                out["store_version"] = m.group(1)
    except Exception as e:  # network, TLS, DNS
        out["error"] = type(e).__name__ + ": " + str(e)[:120]
        st = getattr(e, "code", 0)
        out["status"] = st if isinstance(st, int) else 0
    out["ok"] = 200 <= out["status"] < 400
    return out


def validate(item: dict, checker=None) -> tuple[dict, list[str]]:
    """Return (normalized item, notes). Downgrades labels that the evidence does not support."""
    it = dict(item)
    notes = []
    label = _s(it.get("label")).lower()
    if label not in ALL_LABELS:
        notes.append(f"unknown label '{label}' -> staged")
        label = STAGED
    ev = _s(it.get("evidence"))
    blob = " ".join(_s(it.get(k)) for k in FIELDS)
    for f in FIELDS:
        if not _s(it.get(f)):
            it[f] = "(not recorded)"
            if f in ("what", "evidence"):
                notes.append(f"missing {f}")
    if not ev and label != STAGED:
        notes.append("no evidence -> staged")
        label = STAGED
    if label == "application submitted":
        receipt = _s(it.get("receipt")) or ev
        if not RECEIPT_RX.search(receipt):
            notes.append("application without a submission receipt -> staged (not counted)")
            label = STAGED
    if label in ("feature deployed", "product released"):
        lc = it.get("live_check")
        if checker and it.get("live_url"):
            lc = checker(it["live_url"])
            it["live_check"] = lc
        ok = bool(lc and lc.get("ok"))
        if label == "product released" and not (it.get("available_at") or it.get("live_url")):
            ok = False
            notes.append("product released without a store/public URL")
        exp = _s(it.get("expect_store_version"))
        if ok and exp and lc.get("store_version") and lc["store_version"] != exp:
            ok = False
            notes.append(f"store shows {lc['store_version']}, not {exp}")
        if not ok:
            new = "code merged" if PR_RX.search(blob) else STAGED
            notes.append(f"{label} without a passing live check -> {new}")
            label = new
    if label == "revenue collected":
        try:
            amt = float(it.get("amount") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        if amt <= 0 or not _s(it.get("payment_source")):
            notes.append("revenue without amount and payment source -> staged")
            label = STAGED
    if label == PUBLISHED and not re.search(r"https?://", ev):
        notes.append("content without a public URL -> staged")
        label = STAGED
    if label == "opportunity advanced" and not _s(it.get("who")):
        notes.append("opportunity without a named person or company -> staged")
        label = STAGED
    if label not in (STAGED,) and SCHEDULED_RX.search(_s(it.get("now"))) and not it.get("happened"):
        notes.append("'now' describes something scheduled or drafted -> staged")
        label = STAGED
    if label not in ("feature deployed", "product released") and re.search(r"\bshipped\b", blob, re.I):
        for f in FIELDS:
            it[f] = re.sub(r"\bshipped\b", "merged (not shipped)", _s(it.get(f)), flags=re.I)
        notes.append("'shipped' removed: not live")
    it["label"] = label
    it.setdefault("impact", DEFAULT_IMPACT.get(label, 0))
    if label == STAGED:
        it["impact"] = 0
    it["notes"] = notes
    return it, notes


def no_outcome_lines(activity: dict, items: list[dict], min_tasks: int = NO_OUTCOME_MIN) -> list[str]:
    """activity = {lane: finished_task_count}. Lanes with many tasks and no counted outcome get a plain line."""
    counted = {}
    for it in items:
        if it.get("label") not in (STAGED, "code merged") and it.get("lane"):
            counted[it["lane"]] = counted.get(it["lane"], 0) + int(it.get("count") or 1)
    out = []
    for lane, n in sorted(activity.items(), key=lambda kv: -kv[1]):
        k = counted.get(lane, 0)
        if n >= min_tasks and k == 0:
            out.append(f"{lane}: {n:,} tasks finished, no meaningful outcome.")
        elif n >= min_tasks * 4 and k and n / k >= 300:
            out.append(f"{lane}: {n:,} tasks finished for {k} counted outcome(s).")
    return out


_PROTECTED_TOKEN_RX = re.compile(
    r"\+?1?[\s.-]?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}"      # phone numbers
    r"|\$\s?\d[\d,]*(?:\.\d+)?(?:\s?[KkMmBb]\b)?"            # currency figures
    r"|\d[\d,]*(?:\.\d+)?%?"                                      # plain numbers and percents
)


def _safe_cut(s: str, n: int) -> str:
    """Cut s near n chars without splitting a number, currency figure, phone number or word."""
    if len(s) <= n:
        return s
    spans = [(m.start(), m.end()) for m in _PROTECTED_TOKEN_RX.finditer(s)]
    cut = n
    for a, b in spans:
        if a < cut < b:
            cut = b  # keep the whole figure
            break
    else:
        if cut < len(s) and not s[cut].isspace() and not s[cut - 1].isspace() \
                and not any(b == cut for _a, b in spans):
            sp = s.rfind(" ", 0, cut)
            if sp > n // 2:
                cut = sp
            for a, b in spans:  # backing up must not land inside a figure either
                if a < cut < b:
                    cut = a
                    break
    return s[:cut].rstrip(" ,;:-")


def _clip(s: str, n: int = BULLET_CHARS) -> str:
    s = " ".join(_s(s).split())
    if len(s) <= n:
        return s
    return _safe_cut(s, n - 3) + "..."


def _words(lines) -> int:
    return sum(len(l.split()) for l in lines)


def product_lines(detail: list[dict]) -> list[str]:
    """One line per product: what users can get now, what advanced, what is next. 'shipped' only when available."""
    out = []
    for d in detail:
        hands = _s(d.get("in_users_hands")) or "nothing new"
        adv = _s(d.get("advanced")) or "no change"
        nxt = _s(d.get("next"))
        line = f"- {d.get('product', '?')}. In users' hands: {hands}. Advanced: {adv}." + (f" Next: {nxt}." if nxt else "")
        if not d.get("available"):
            line = re.sub(r"\bshipped\b", "merged (not shipped)", line, flags=re.I)
        out.append(_clip(line, 330))
    return out


def built_lines(items: list[dict], data: dict) -> list[str]:
    """Merged or staged work, so it is visible without inflating outcomes (Rodney t1718u)."""
    rows = [x for x in items if x["label"] in NOT_IN_HANDS and x.get("section") in ("products", "capabilities", "built")]
    out = []
    for x in rows:
        body = x.get("short") or f"{x['what']}. Remaining: {x['remaining']}"
        out.append(f"- [{x['label']}] {_clip(body, 260)}")
    for b in data.get("built") or []:
        b = re.sub(r"\bshipped\b", "merged (not shipped)", _s(b), flags=re.I)
        out.append(_clip(b if b.startswith("- [") else "- [code merged] " + b, 300))
    return out or ["- Nothing merged or staged in this window."]


def classify_pr(title: str) -> str:
    t = re.sub(r"^T-\d+[:\s-]*", "", title).lower()
    if re.match(r"(review|re-review)\b", t):
        return "review"
    if t.startswith("test") or re.search(r"\b(add|expand) (unit |browser )?tests\b|\btest coverage\b", t):
        return "test"
    if re.match(r"(docs?|document|changelog|readme|align .*doc)", t) or "changelog" in t:
        return "docs"
    if re.match(r"(ci|chore|build|bump|patch .*advisor|restore green)", t):
        return "ci/deps"
    if t.startswith("fix") or re.match(r"(keep|preserve|recover|handle|ignore|reject|guard|prevent|avoid|correct|stop)\b", t):
        return "fix"
    return "feature"


def pr_rollup(prs: dict, examples: int = 4) -> list[str]:
    """prs = {repo: [{number,title}]} -> one line per repo: counts by kind plus example capabilities."""
    out = []
    for repo, rows in sorted(prs.items(), key=lambda kv: -len(kv[1])):
        if not rows:
            continue
        kinds = {}
        for r in rows:
            kinds.setdefault(classify_pr(r["title"]), []).append(r)
        feats = sorted(kinds.get("feature", []), key=lambda r: r.get("mergedAt", ""), reverse=True)[:examples]
        ex = "; ".join(f"#{r['number']} {re.sub(r'^T-[0-9]+[: -]*', '', r['title'])[:60]}" for r in feats)
        counts = ", ".join(f"{k} {len(v)}" for k, v in sorted(kinds.items(), key=lambda kv: -len(kv[1])))
        out.append(f"{repo}: {len(rows)} merged ({counts})" + (f". Examples: {ex}" if ex else ""))
    return out


def merged_prs(since: str, until: str, repos=PRODUCT_REPOS, owner: str = "rodneyg", timeout: int = 25) -> dict:
    """Merged PR titles per repo via gh (search API, one call per repo). Empty dict on any failure."""
    import subprocess
    out = {}
    for r in repos:
        try:
            cp = subprocess.run(["gh", "pr", "list", "-R", f"{owner}/{r}", "--state", "merged", "--limit", "300",
                                 "--search", f"merged:{since}..{until}", "--json", "number,title,mergedAt"],
                                capture_output=True, text=True, timeout=timeout)
            if cp.returncode == 0 and cp.stdout.strip():
                out[r] = json.loads(cp.stdout)
        except Exception:
            continue
    return out


def workstreams_from(names: list[str]) -> dict:
    """Cluster verified ticket names into workstreams with WORKSTREAMS rules. Returns {workstream: count}."""
    out = {}
    for n in names:
        low = n.lower()
        k = "Unclassified"
        for lab, rx in WORKSTREAMS:
            if re.search(rx, low):
                k = lab
                break
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


_REPO_WS = {"safedose": "Product: SafeDose", "vouch": "Product: Vouch", "screenhawk": "Product: ScreenHawk",
            "phantom": "Product: Phantom", "safe": "Product: Safe iOS",
            "example-owner-site": "Product: other repos and site", "safe-dose-landing-page": "Product: SafeDose"}
_BUILT_RX = re.compile(r"^([A-Za-z0-9_.-]+): (\d+) merged")


def workstream_outcomes(ws, items: list | None, built: list | None, extra: dict | None = None) -> list[dict]:
    """ws = {workstream: verified ticket count}. Attach what each workstream actually produced:
    verified result items (released, collected, applied) by product or lane, plus merged PRs per repo
    (built, not counted as users' outcomes). 'no outcome recorded' stays only when there is nothing."""
    if not isinstance(ws, dict):
        return list(ws or [])
    res = {k: [] for k in ws}
    prs = {k: 0 for k in ws}

    def classify(text: str) -> str:
        for lab, rx in WORKSTREAMS:
            if re.search(rx, text.lower()):
                return lab
        return ""
    for x in items or []:
        if not (x.get("happened") or x.get("label") in ("product released", "revenue collected", "application submitted")):
            continue
        what = _s(x.get("what"))
        lane = _s(x.get("lane"))
        if x.get("label") == "product released":
            key = classify(what.split(" ")[0])
        elif lane == "Applications and jobs":
            key = "Jobs: applications"
        elif lane == "Money and consulting":
            key = classify(what) or "Money: other"
        else:
            key = classify(what)
        if key:
            res.setdefault(key, []).append(what)
    for line in built or []:
        m = _BUILT_RX.match(_s(line))
        if not m:
            continue
        key = _REPO_WS.get(m.group(1).lower())
        if key:
            prs[key] = prs.get(key, 0) + int(m.group(2))
    out = []
    for name, n in ws.items():
        parts = []
        if res.get(name):
            parts.append("; ".join(res[name][:3]))
        if prs.get(name):
            parts.append(f"{prs[name]} PRs merged (built, not yet counted as users' outcomes)" if res.get(name)
                         else f"no release today; {prs[name]} PRs merged (built, not yet in users' hands)")
        if (extra or {}).get(name):
            parts.insert(0, extra[name])
        out.append({"name": name, "tickets": n, "outcome": "; ".join(parts)})
    return out


def workstream_lines(ws) -> list[str]:
    """ws = [{name, tickets, outcome}] or {name: count}. Outcome text is required to read as a result."""
    if isinstance(ws, dict):
        ws = [{"name": k, "tickets": v} for k, v in ws.items()]
    out = []
    for w in ws:
        oc = _s(w.get("outcome")) or "no outcome recorded"
        out.append(_clip(f"  {w.get('name')}: {int(w.get('tickets') or 0):,} verified tickets -> {oc}", 260))
    return out



BINDING_HEADING = "BINDING CONSTRAINTS BY OBJECTIVE"


def binding_constraint_lines(data: dict | None = None, queue: Path | None = None) -> list[str]:
    """t1725u: per objective, the outcome metric and its change, the constraint,
    what was done against it, and whether it waits on Rodney."""
    if data and data.get("binding_constraint_lines"):
        rows = list(data["binding_constraint_lines"])
        return [r if str(r).startswith("- ") else "- " + str(r) for r in rows]
    try:
        import specialist_objectives as so
        q = queue or Path((data or {}).get("queue") or Q)
        lines = so.report_lines(q, data)
    except Exception:
        lines = ["- Specialist objectives file not available."]
    out = []
    for line in lines:
        out.append(line if str(line).startswith("- ") else "- " + str(line))
    return out or ["- No specialist objectives file on disk."]



def _et_short(iso: str) -> str:
    try:
        t = dt.datetime.fromisoformat(_s(iso).replace("Z", "+00:00"))
        t = t if t.tzinfo else t.replace(tzinfo=ET)
        return f"{t.astimezone(ET):%b %-d %-I:%M %p} ET"
    except ValueError:
        return _s(iso) or "unknown time"


def _load_scoreboard(queue: Path | None = None) -> dict:
    try:
        d = json.loads((Path(queue or Q) / "state" / "bets_scoreboard.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _jobs_board_entry(sb: dict) -> dict:
    ents = sb.get("entries")
    if isinstance(ents, dict) and ents:
        k = _s(sb.get("latest")) if _s(sb.get("latest")) in ents else sorted(ents)[-1]
        return ents[k] if isinstance(ents[k], dict) else {}
    return {}


def bets_scoreboard_lines(queue: Path | None = None) -> list[str]:
    """Read-only view of state/bets_scoreboard.json. Missing or empty file: say so, invent nothing."""
    sb = _load_scoreboard(queue)
    jobs = _jobs_board_entry(sb)
    bets = sb.get("bets") if isinstance(sb.get("bets"), dict) else {}
    if not (jobs or bets):
        return ["- Bets scoreboard: scoreboard not written yet (state/bets_scoreboard.json)."]
    out = [f"- Source: state/bets_scoreboard.json, updated {_s(sb.get('updated_at')) or 'time not recorded'}. Read only; numbers as written there."]
    if jobs:
        a = jobs.get("apps_sent_receipted") or {}
        iv = jobs.get("interviews_scheduled") or {}
        rp = jobs.get("replies") or {}
        ia = jobs.get("intros_attempted") or {}
        out.append(
            f"- Jobs bet ({_s(jobs.get('bet'))}, entry {_s(jobs.get('generated_at'))}): receipted applications "
            f"{a.get('week_to_date', '?')} of {a.get('target_week', '?')} this week ({a.get('pct_of_week_target', '?')}%), "
            f"{a.get('today', '?')} today; interviews {iv.get('toward_goal', '?')} of {iv.get('goal', '?')} toward the "
            f"{_s(iv.get('goal_window'))} goal; replies this week {rp.get('week_to_date', '?')}; "
            f"intros attempted {ia.get('attempted', '?')} of {ia.get('target', '?')}.")
    b = bets.get("build_in_public") or {}
    if b:
        daily = b.get("daily") or []
        counted = [d["deltas"]["combined_counted"] for d in daily
                   if isinstance(d, dict) and isinstance(d.get("deltas"), dict)
                   and isinstance(d["deltas"].get("combined_counted"), (int, float))]
        posts = sum(len(d.get("posted") or []) for d in daily if isinstance(d, dict))
        note = _s(daily[-1].get("note")) if daily and isinstance(daily[-1], dict) else ""
        goal = b.get("goal")
        goal_txt = f"{goal:,}" if isinstance(goal, int) else (_s(goal) or "?")
        out.append(
            f"- Build in public ({_s(b.get('start'))} to {_s(b.get('end'))}): goal {goal_txt} new followers or subscribers combined; "
            f"counted so far {sum(counted):,}; posts published {posts}." + (f" Latest note: {note}." if note else ""))
    g = bets.get("agentos_as_a_service") or {}
    if g:
        daily = [d for d in (g.get("daily") or []) if isinstance(d, dict)]
        last = daily[-1] if daily else {}
        out.append(
            f"- AgentOS as a service ({_s(g.get('start'))} to {_s(g.get('end'))}): goal {_s(g.get('goal'))}. "
            + (f"Latest row {_s(last.get('date'))}: pilots won {last.get('pilots_won', '?')}, calls booked {last.get('calls_booked', '?')}, "
               f"outreach sent {last.get('outreach_sent', '?')}, replies {last.get('replies', '?')}, outreach drafted {last.get('outreach_drafted', '?')}."
               if last else "No daily rows written yet."))
    return out



def live_mini_ops_metric(queue: Path | None = None, now: dt.datetime | None = None) -> str:
    """Live Mini host snapshot for the binding-constraint health line.

    Always reads current disk, swap, load, and Gemini lane flags. Never returns a
    hardcoded or previously written status note. The timestamp is when this
    snapshot was taken.
    """
    import json
    import os
    import shutil
    import subprocess
    q = Path(queue or Q)
    now = now or dt.datetime.now(ET)
    if now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    else:
        now = now.astimezone(ET)
    stamp = f"{now:%b %-d %-I:%M %p} ET"
    try:
        du = shutil.disk_usage(str(Path.home()))
        free_gib = du.free / (1024 ** 3)
        used_pct = 100.0 * du.used / du.total if du.total else -1
        disk = f"disk {free_gib:.0f} GiB free ({used_pct:.0f}% used)"
    except OSError:
        disk = "disk reading failed"
    swap = "swap reading failed"
    try:
        proc = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=10)
        mm = re.search(r"total = ([\d.]+)M\s+used = ([\d.]+)M\s+free = ([\d.]+)M", proc.stdout or "")
        if mm:
            total, used, free = (float(mm.group(i)) for i in (1, 2, 3))
            swap = f"swap {free:.0f} MB free of {total:.0f} MB ({used:.0f} MB used)"
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    try:
        load1, load5, load15 = os.getloadavg()
        load = f"load {load1:.2f} (5m {load5:.2f}, 15m {load15:.2f})"
    except OSError:
        load = "load reading failed"
    gemini = "Gemini lane state unknown"
    expired = (q / "state" / "AGY_AUTH_EXPIRED").exists()
    agy_bin = (Path.home() / ".local" / "bin" / "agy").is_file()
    breaker_state = ""
    last_ok = ""
    try:
        br = (json.loads((q / "dispatch" / "breaker.json").read_text(encoding="utf-8")).get("agy") or {})
        breaker_state = str(br.get("state") or "")
        at = (br.get("last_success") or {}).get("at")
        if at:
            try:
                last_ok = dt.datetime.fromtimestamp(float(at), ET).strftime("%b %-d %-I:%M %p ET")
            except (OSError, ValueError, TypeError):
                last_ok = ""
    except (OSError, ValueError):
        pass
    quota_note = ""
    qp = q / "GEMINI_QUOTA.txt"
    if qp.is_file():
        try:
            body = qp.read_text(encoding="utf-8", errors="replace")
            reset = ""
            for line in body.splitlines():
                if line.startswith("RESET_ET="):
                    reset = line.split("=", 1)[1].strip()
                    break
            # A quota flag is only current if it has not yet reached RESET_ET.
            current_hold = False
            if reset:
                try:
                    rst = dt.datetime.strptime(reset[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
                    current_hold = now < rst
                except ValueError:
                    current_hold = False
            if current_hold:
                quota_note = f"quota hold until {reset} ET"
            else:
                quota_note = ""  # expired Nov 21 flag must not be cited as current
        except OSError:
            pass
    if expired:
        gemini = "Gemini lane down: Antigravity sign-in expired (state/AGY_AUTH_EXPIRED)"
    elif breaker_state and breaker_state not in ("closed",):
        gemini = f"Gemini lane breaker is {breaker_state}"
    elif quota_note:
        gemini = f"Gemini lane {quota_note}"
    elif agy_bin:
        gemini = "Gemini lane up (sign-in marker clear, breaker closed)"
        if last_ok:
            gemini += f"; last success {last_ok}"
    else:
        gemini = "Gemini lane: agy binary not installed at ~/.local/bin/agy"
    return f"Live {stamp}: {disk}; {swap}; {load}. {gemini}."


def refresh_binding_metrics(lines: list[str], queue: Path | None = None, money: dict | None = None,
                            stores: dict | None = None) -> list[str]:
    """Rewrite the Metric part of the Jobs, Launch Lead and Products binding lines from live sources on every run
    (jobs.csv and jobs.meta.json, the Stripe read, the public store listings, the bets scoreboard). The Constraint
    and Against-it text stays as the specialist wrote it."""
    q = Path(queue or Q)
    new = {}
    jl = _jobs_sheet_receipt_line(q)
    if jl:
        board = (_jobs_board_entry(_load_scoreboard(q)).get("apps_sent_receipted") or {})
        tail = (f" Scoreboard: {board.get('week_to_date')} of {board.get('target_week')} receipted applications this week."
                if board.get("week_to_date") is not None else "")
        jl = re.sub(r"live read (\S+?),", lambda mm: "live read " + _et_short(mm.group(1)) + ",", jl, count=1)
        new["Jobs"] = jl.rstrip(".") + "." + tail
    if money and money.get("as_of"):
        paid = money.get("paid_sessions") or []
        total = sum(float(x.get("amount") or x.get("amount_total") or 0) for x in paid) / 100.0
        new["Launch Lead"] = (f"${total:,.2f} collected from {len(paid)} paid Stripe sessions this month "
                              f"(live Stripe read {_et_short(money['as_of'])}).")
    if stores:
        bits = []
        for prod in ("Vouch", "ScreenHawk"):
            r = stores.get(prod)
            if r and r.get("ok"):
                bits.append(f"{prod} {r.get('store', 'store')} {r['version']} ({users_text(r)}, updated {r.get('updated') or 'n/a'})")
        if bits:
            new["Products"] = "Live " + _et_short(max((_s(r.get('checked_et')) for r in stores.values()), default="")) + ": " + "; ".join(bits) + "."
    live_ops = live_mini_ops_metric(q)
    if live_ops:
        new["Mini Ops"] = live_ops
    out = []
    for ln in lines:
        m = re.match(r"^- (Jobs|Launch Lead|Products|Mini Ops)\. Metric: (.*?) ((?:Change: .*?\. )?Constraint: .*)$", str(ln), re.S)
        if m and m.group(1) in new:
            out.append(f"- {m.group(1)}. Metric: {new[m.group(1)]} {m.group(3)}")
        else:
            out.append(ln)
    return out


WEEKLY_SECTION_HEADINGS = (
    "TOP 5 ACCOMPLISHMENTS (ranked by impact)",
    "PRODUCTS SHIPPED OR MEANINGFULLY ADVANCED",
    "REVENUE GENERATED AND CUSTOMER OPPORTUNITIES ADVANCED",
    "EMPLOYMENT OPPORTUNITIES ADVANCED",
    "RELATIONSHIPS AND NETWORK ADVANCED",
    "CONTENT PRODUCED (published vs drafted)",
    "IMPORTANT CAPABILITIES GAINED",
    BUILT_HEADING,
    "IMPORTANT FAILURES AND UNRESOLVED CONSTRAINTS",
    BINDING_HEADING,
    "NEXT 3 HIGHEST-VALUE OUTCOMES WE ARE PURSUING",
    "OPERATIONS (secondary: activity, not results)",
)
DAILY_HEADINGS = (
    "What actually changed",
    "Opportunities created",
    "What reached users",
    "What remains blocked",
    "What we're doing next",
)
# Existing weekly sections mapped onto the five daily headings (rename/reorder only).
DAILY_SECTION_MAP = {
    "TOP 5 ACCOMPLISHMENTS (ranked by impact)": "What actually changed",
    "IMPORTANT CAPABILITIES GAINED": "What actually changed",
    BUILT_HEADING: "What actually changed",
    "OPERATIONS (secondary: activity, not results)": "What actually changed",
    "REVENUE GENERATED AND CUSTOMER OPPORTUNITIES ADVANCED": "Opportunities created",
    "EMPLOYMENT OPPORTUNITIES ADVANCED": "Opportunities created",
    "RELATIONSHIPS AND NETWORK ADVANCED": "Opportunities created",
    "PRODUCTS SHIPPED OR MEANINGFULLY ADVANCED": "What reached users",
    "CONTENT PRODUCED (published vs drafted)": "What reached users",
    "IMPORTANT FAILURES AND UNRESOLVED CONSTRAINTS": "What remains blocked",
    BINDING_HEADING: "What remains blocked",
    "NEXT 3 HIGHEST-VALUE OUTCOMES WE ARE PURSUING": "What we're doing next",
}
_DAILY_PLACEHOLDER = {
    "- Nothing verified.",
    "- No verified outcomes in this window.",
    "- Nothing merged or staged in this window.",
    "- none recorded",
    "- no operations data",
}
_TRIM_NOTE_RX = re.compile(r"^\(.*trimmed to fit a 3-minute read")


def _is_daily_placeholder(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if s in _DAILY_PLACEHOLDER:
        return True
    return bool(re.fullmatch(r"\d+\. \(not set\)", s))


def _daily_from_weekly(lines: list[str]) -> list[str]:
    """Rename and reorder weekly sections onto the five daily headings. No new content."""
    heads = set(WEEKLY_SECTION_HEADINGS)
    preamble: list[str] = []
    sections = {h: [] for h in WEEKLY_SECTION_HEADINGS}
    footer: list[str] = []
    cur = None
    for line in lines:
        if line in heads:
            cur = line
            continue
        if cur is None:
            preamble.append(line)
            continue
        if _TRIM_NOTE_RX.match(line):
            footer.append(line)
            continue
        sections[cur].append(line)

    def tidy(body: list[str]) -> list[str]:
        out = list(body)
        while out and out[0] == "":
            out.pop(0)
        while out and out[-1] == "":
            out.pop()
        return out

    groups = {h: [] for h in DAILY_HEADINGS}
    for wh in WEEKLY_SECTION_HEADINGS:
        body = tidy(sections[wh])
        if not any(not _is_daily_placeholder(ln) for ln in body):
            continue
        dh = DAILY_SECTION_MAP[wh]
        sub = "Operations" if wh.startswith("OPERATIONS") else wh
        if groups[dh]:
            groups[dh].append("")
        groups[dh].append(sub)
        groups[dh].extend(body)

    out = list(preamble)
    while out and out[-1] == "":
        out.pop()
    for dh in DAILY_HEADINGS:
        out += ["", dh]
        body = groups[dh]
        if not body:
            out.append("None recorded today")
        else:
            out.extend(body)
    if footer:
        out += [""] + footer
    return out


def render(data: dict, *, title: str, word_cap: int = RESULTS_WORD_CAP, checker=None, layout: str = "weekly") -> str:
    """data: {window, items:[...], failures:[str], next:[str], activity:{lane:n}, operations:[str], goals:[str]}"""
    items = [validate(x, checker)[0] for x in data.get("items", [])]
    counted = [x for x in items if x["label"] != STAGED]
    top = sorted(counted, key=lambda x: -float(x.get("impact") or 0))[:TOP_N]
    L = [title]
    if data.get("window"):
        L.append(f"Window: {data['window']}.")
    if data.get("goals"):
        L.append("Goals: " + "; ".join(data["goals"]) + ".")
    L.append("Labels: revenue collected, product released, feature deployed (live URL checked), application submitted "
             "(receipt), opportunity advanced (named party), code merged. Staged = scheduled or drafted, not a result.")
    L += ["", "TOP 5 ACCOMPLISHMENTS (ranked by impact)"]
    if not top:
        L.append("- No verified outcomes in this window.")
    for i, x in enumerate(top, 1):
        L.append(f"{i}. [{x['label'].upper()}] {_clip(x['what'], 200)}")
        L.append(f"   Before: {_clip(x['before'], 100)} | Now: {_clip(x['now'], 170)}")
        L.append(f"   Why it matters: {_clip(x['why'], 100)}")
        L.append(f"   Evidence: {_clip(x['evidence'], 150)}")
        L.append(f"   Remaining: {_clip(x['remaining'], 120)}")
    names = {"products": "PRODUCTS SHIPPED OR MEANINGFULLY ADVANCED",
             "revenue": "REVENUE GENERATED AND CUSTOMER OPPORTUNITIES ADVANCED",
             "employment": "EMPLOYMENT OPPORTUNITIES ADVANCED",
             "relationships": "RELATIONSHIPS AND NETWORK ADVANCED",
             "content": "CONTENT PRODUCED (published vs drafted)",
             "capabilities": "IMPORTANT CAPABILITIES GAINED"}
    top_ids = {id(x) for x in top}
    for sec in SECTIONS:
        L += ["", names[sec]]
        if sec == "revenue" and data.get("revenue_line"):
            L.append("- " + _clip(data["revenue_line"], 300))
        rows = [x for x in items if x.get("section") == sec
                and not (sec in ("products", "capabilities") and x["label"] in NOT_IN_HANDS)]
        rows.sort(key=lambda x: (x["label"] == STAGED, -float(x.get("impact") or 0)))
        shown = 0
        for x in rows:
            if shown >= SECTION_MAX:
                L.append(f"- (+{len(rows) - shown} more in the weekly JSON)")
                break
            if id(x) in top_ids:
                n = [id(t) for t in top].index(id(x)) + 1
                extra = f" Detail: {x['detail']}" if x.get("detail") else ""
                L.append(f"- See Top 5 #{n}: {_clip(x['what'] + '.' + extra, 420)}")
            else:
                body = x.get("short") or f"{x['what']}. Now: {x['now']}. Evidence: {x['evidence']}"
                L.append(f"- [{x['label']}] {_clip(body, 230)}")
            shown += 1
        if not rows and not (sec == "revenue" and data.get("revenue_line")):
            L.append("- Nothing verified.")
        if sec == "products" and data.get("products_detail"):
            L += ["", "PER-PRODUCT STATUS (in users' hands / advanced / next)"]
            L += product_lines(data["products_detail"])
    L += ["", BUILT_HEADING]
    L += built_lines(items, data)
    L += ["", "IMPORTANT FAILURES AND UNRESOLVED CONSTRAINTS"]
    fails = no_outcome_lines(data.get("activity") or {}, items) + list(data.get("failures") or [])
    for x in items:
        for n in x.get("notes") or []:
            if "->" in n or "removed" in n:
                fails.append(f"Downgraded: {_clip(x['what'], 90)} ({n}).")
    for f in fails[: SECTION_MAX + 4] or ["- none recorded"]:
        L.append(f if f.startswith("- ") else "- " + _clip(f, 210))
    L += ["", BINDING_HEADING]
    for line in binding_constraint_lines(data):
        L.append(_clip(line, 360) if line.startswith("- ") else "- " + _clip(line, 360))
    L += ["", "NEXT 3 HIGHEST-VALUE OUTCOMES WE ARE PURSUING"]
    for i, n in enumerate((data.get("next") or ["(not set)"])[:NEXT_N], 1):
        L.append(f"{i}. {_clip(n, NEXT_ITEM_CHARS)}")
    # length cap on the results part: trim section bullets from the bottom-most sections first
    # t1725u: never trim Binding constraints by objective (protected heading).
    trimmed = 0
    fstart = L.index("IMPORTANT FAILURES AND UNRESOLVED CONSTRAINTS")
    bind_at = L.index(BINDING_HEADING)
    while _words(L) > word_cap:
        # 1) lowest section bullet that is not the only bullet under its heading
        cand = [i for i, l in enumerate(L) if l.startswith("- [") and L[i - 1].startswith("- ")
                and i < bind_at]
        if not cand:
            # 2) failure bullets beyond the first four (no-outcome lines come first, so they survive)
            fs = [i for i in range(fstart + 1, bind_at) if L[i].startswith("- ")]
            cand = fs[4:]
        if not cand:
            break
        L.pop(cand[-1])
        trimmed += 1
        fstart = L.index("IMPORTANT FAILURES AND UNRESOLVED CONSTRAINTS")
        bind_at = L.index(BINDING_HEADING)
    if _words(L) > word_cap:  # 3) hard cap: shorten the longest lines
        for i in sorted(range(len(L)), key=lambda i: -len(L[i]))[:40]:
            if _words(L) <= word_cap:
                break
            L[i] = _clip(L[i], 110)
    if trimmed:
        L.append(f"({trimmed} lower-ranked bullets trimmed to fit a 3-minute read; full list in the JSON)")
    if data.get("bets_lines"):
        L += ["", "BETS SCOREBOARD (goal progress)"] + [x if x.startswith("- ") else "- " + x for x in data["bets_lines"]]
    L += ["", "OPERATIONS (secondary: activity, not results)"]
    ops = list(data.get("operations") or ["- no operations data"])[:14]
    if data.get("workstreams"):
        ops.append("Per-workstream (verified tickets -> what they produced):")
        ops += workstream_lines(data["workstreams"])
    for o in ops[:30]:
        L.append(o if o.startswith(("- ", "  ")) else "- " + _clip(o, 300))
    if layout == "daily":
        L = _daily_from_weekly(L)
    text = "\n".join(L) + "\n"
    return re.sub("[\u2013\u2014]", ",", text)


def latest_weekly(root: Path | None = None) -> dict:
    """Most recent reports/weekly-results-YYYYMMDD.json (the structured twin of the weekly report)."""
    root = root or Q
    files = sorted((root / "reports").glob("weekly-results-*.json"))
    if not files:
        return {}
    try:
        d = json.loads(files[-1].read_text())
        d["_file"] = files[-1].name
        return d
    except (OSError, ValueError):
        return {}


_HOURS_ACTUAL_RE = re.compile(
    r"Done \(wall-clock hours with SUCCESS work underway, since midnight ET\):\s*([\d.]+)\s*h"
)
_HOURS_PROJ_RE = re.compile(
    r"Projected wall-clock productive hours by midnight:\s*([\d.]+)\s*h"
)


def parse_hours_today(text: str) -> dict | None:
    """Pull hours_today actual (wall-clock done) and projected values from script output."""
    a = _HOURS_ACTUAL_RE.search(text or "")
    p = _HOURS_PROJ_RE.search(text or "")
    if not a or not p:
        return None
    return {"actual": float(a.group(1)), "projected": float(p.group(1))}


def hours_today_snapshot(queue: Path | None = None, now: dt.datetime | None = None) -> dict | None:
    """Run hours_today.py and return {actual, projected}, or None if it cannot be read."""
    queue = Path(queue or Q)
    script = Path(__file__).resolve().parent / "hours_today.py"
    if not script.is_file():
        return None
    cmd = [sys.executable, str(script), "--queue-root", str(queue)]
    if now is not None:
        cmd += ["--date", now.strftime("%Y-%m-%d")]
    try:
        out = subprocess.check_output(cmd, text=True, timeout=60, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_hours_today(out)



ET = ZoneInfo("America/Detroit")
_PR_RX = re.compile(r"(?:github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)|\b(?:(?P<repo>[A-Za-z0-9_.-]+)\s+)?PR\s*#?(?P<num>\d+)\b)", re.I)
_HOST_RX = re.compile(r"\b(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:/[^\s)>\],]*)?", re.I)
_BUNDLE_WIN_RX = re.compile(
    r"\b(?:bundle|payload|entry-[\da-f]+)\b[^.!\n]{0,100}\b(?:shrink|shrank|smaller|reduced|size win|cut to|down to)\b",
    re.I,
)
_OWES_RX = re.compile(r"\bowes\b.{0,80}corrected time|\bcorrected times to\b|PROMISE-OVERDUE", re.I)
_LILLIE_RX = re.compile(r"Lillie Mae", re.I)
_MEASURED_SIZE_RX = re.compile(r"(\d+(?:\.\d+)?)\s*(kB|MB|GB|bytes)\b", re.I)


def _as_et(when: dt.datetime | None = None) -> dt.datetime:
    """America/Detroit datetime. Naive values are treated as already-ET local times."""
    if when is None:
        return dt.datetime.now(ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def github_pr_state(repo: str, number: int, runner=None) -> dict | None:
    """Live PR state from gh (state, draft, merge commit, mergedAt). None if it cannot be read."""
    runner = runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=25))
    repo = repo.strip()
    if "/" not in repo:
        repo = f"rodneyg/{repo}"
    try:
        cp = runner(["gh", "pr", "view", str(int(number)), "-R", repo,
                     "--json", "number,title,state,isDraft,mergedAt,mergeCommit,url"])
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None
    if getattr(cp, "returncode", 1) != 0 or not (getattr(cp, "stdout", "") or "").strip():
        return None
    try:
        data = json.loads(cp.stdout)
    except ValueError:
        return None
    sha = ""
    mc = data.get("mergeCommit") or {}
    if isinstance(mc, dict):
        sha = (mc.get("oid") or "")[:8]
    merged_at = data.get("mergedAt") or ""
    merged_et = ""
    if merged_at:
        try:
            merged_et = _as_et(dt.datetime.fromisoformat(merged_at.replace("Z", "+00:00"))).strftime("%-I:%M %p ET")
        except ValueError:
            merged_et = merged_at
    return {"repo": repo, "number": int(data.get("number") or number), "title": data.get("title") or "",
            "state": (data.get("state") or "").upper(), "is_draft": bool(data.get("isDraft")),
            "sha": sha, "merged_at": merged_at, "merged_et": merged_et, "url": data.get("url") or ""}


def application_usage(queue: Path | None = None, include_pending: bool = False):
    """Reuse apply_guard.load_usage: count by URL, then company plus role."""
    import apply_guard as ag
    return ag.load_usage(queue=queue, include_pending=include_pending)


_ACTIVE_SEND_STATUSES = {
    "queued", "held-draft", "approved", "ready", "scheduled", "reserved", "pending",
}
_DONE_SEND_STATUSES = {
    "sent", "already-in-sent", "superseded", "cancelled", "canceled", "failed",
    "skipped", "bounced", "dead",
}
_TASK_JOB_LABELS = {
    "MON-1130-TOP10": "com.exampleowner.demand.mon1130-top10",
    "BAMBOO-MEMBERSHIP-AMANDA": "com.exampleowner.bamboo-amanda",
}
_WEEKDAY_NUM = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2, "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4, "sat": 5, "saturday": 5, "sun": 6, "sunday": 6,
}
_MONTH_NUM = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_NAMED_TZ = {
    "ET": "America/Detroit", "EST": "America/Detroit", "EDT": "America/Detroit",
    "CT": "America/Chicago", "CST": "America/Chicago", "CDT": "America/Chicago",
    "PT": "America/Los_Angeles", "PST": "America/Los_Angeles", "PDT": "America/Los_Angeles",
    "MT": "America/Denver", "MST": "America/Denver", "MDT": "America/Denver",
}
_TIME_CORE = r"(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)"
_TZ_CORE = r"(ET|EST|EDT|CT|CST|CDT|PT|PST|PDT|MT|MST|MDT)"
_WD_CORE = r"(Mon(?:day)?|Tue(?:s(?:day)?)?|Wed(?:nes(?:day)?)?|Thu(?:rs(?:day)?)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)"
_MON_CORE = r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
# Separate patterns so named groups never collide (Python 3.9 used by the Mini runner).
_DATE_MONTH_RX = re.compile(
    r"(?:" + _WD_CORE + r"\s+)?" + _MON_CORE + r"\s+(\d{1,2})(?:(?:st|nd|rd|th))?"
    r"(?:,?\s+(20\d{2}))?(?:[,\s]+" + _TIME_CORE + r"(?:\s+" + _TZ_CORE + r")?)?",
    re.I,
)
_DATE_ISO_RX = re.compile(
    r"(20\d{2}-\d{2}-\d{2})(?:[ T](\d{1,2}):(\d{2})(?:\s*(a\.?m\.?|p\.?m\.?))?)?(?:\s+" + _TZ_CORE + r")?",
    re.I,
)
_DATE_WEEKDAY_RX = re.compile(
    _WD_CORE + r"\s+" + _TIME_CORE + r"(?:\s+" + _TZ_CORE + r")?",
    re.I,
)

_LIVE_STATUS_OK = {200, 201, 202, 204, 301, 302, 303, 307, 308}
_HEALTH_OK_RX = re.compile(
    r"\b(?:returns?\s+(?:200|201|202|204|301|302|303|307|308)|is live|loads(?:\s+ok)?|HTTP\s*200)\b",
    re.I,
)
_DNS_FAIL_RX = re.compile(
    r"does not resolve(?:\s*\(DNS\))?|\bDNS\b|domain down|TLS fails|fix DNS first",
    re.I,
)


def _clock_time(h, minute, ampm) -> dt.time | None:
    try:
        hour = int(h)
        minute = int(minute or 0)
    except (TypeError, ValueError):
        return None
    ap = re.sub(r"[.\s]", "", (ampm or "")).lower()
    if ap.startswith("p") and hour != 12:
        hour += 12
    elif ap.startswith("a") and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return dt.time(hour, minute)


def _event_timezone(name: str | None) -> ZoneInfo:
    return ZoneInfo(_NAMED_TZ.get((name or "ET").upper(), "America/Detroit"))


def weekday_event_date(weekday: int, now: dt.datetime) -> dt.date:
    """Calendar date meant by a bare weekday in a 'next' list, relative to now.

    Monday-Saturday use the Monday-start week that contains now. Sunday evening
    treats Mon-Sat names as the coming week (tomorrow is Monday).
    """
    now = _as_et(now)
    if now.weekday() == 6 and weekday != 6:
        return now.date() + dt.timedelta(days=(weekday - 6) % 7)
    monday = now.date() - dt.timedelta(days=now.weekday())
    return monday + dt.timedelta(days=weekday)


def _dated_event_from(kind: str, m: re.Match, now: dt.datetime) -> dt.datetime | None:
    """Parse one dated/timed match into an aware ET datetime, or None if undated."""
    now = _as_et(now)
    g = m.groups()
    if kind == "month":
        # (wd, month, day, year, h, min, ampm, tz)
        wd, month, day, year, h, minute, ampm, tzname = (list(g) + [None] * 8)[:8]
        month_n = _MONTH_NUM.get((month or "").lower())
        try:
            day_n = int(day)
            year_n = int(year) if year else now.year
        except (TypeError, ValueError):
            return None
        if not month_n:
            return None
        try:
            when_date = dt.date(year_n, month_n, day_n)
        except ValueError:
            return None
        when_time = _clock_time(h, minute, ampm) if h is not None else dt.time(23, 59)
        tz = _event_timezone(tzname)
    elif kind == "iso":
        # (iso, ih, imin, iampm, tz)
        iso, h, minute, ampm, tzname = (list(g) + [None] * 5)[:5]
        try:
            when_date = dt.date.fromisoformat(iso)
        except ValueError:
            return None
        when_time = _clock_time(h, minute, ampm) if h is not None else dt.time(23, 59)
        tz = _event_timezone(tzname)
    elif kind == "weekday":
        # (wd, h, min, ampm, tz)
        wd, h, minute, ampm, tzname = (list(g) + [None] * 5)[:5]
        wd_n = _WEEKDAY_NUM.get((wd or "").lower())
        when_time = _clock_time(h, minute, ampm)
        if wd_n is None or when_time is None:
            return None
        when_date = weekday_event_date(wd_n, now)
        tz = _event_timezone(tzname)
    else:
        return None
    if when_time is None:
        return None
    try:
        local = dt.datetime.combine(when_date, when_time, tzinfo=tz)
    except (ValueError, TypeError):
        return None
    return local.astimezone(ET)


def iter_dated_events(text: str, now: dt.datetime):
    """Yield (start, end, et_datetime) for dated/timed events in text."""
    now = _as_et(now)
    found = []
    for kind, rx in (("month", _DATE_MONTH_RX), ("iso", _DATE_ISO_RX), ("weekday", _DATE_WEEKDAY_RX)):
        for m in rx.finditer(text or ""):
            when = _dated_event_from(kind, m, now)
            if when is not None:
                found.append((m.start(), m.end(), when))
    found.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    used = []
    for a, b, when in found:
        if any(a < ub and b > ua for ua, ub in used):
            continue
        used.append((a, b))
        yield a, b, when


# Clause separators: a comma is a separator unless it is a thousands separator ("$22,000").
_CLAUSE_SPLIT = r"(,(?!\d{3}(?!\d))|;)"


def filter_past_dated_events(text: str, now: dt.datetime) -> str:
    """Remove dated/timed events whose time has already passed relative to now (ET).

    Clauses whose only dated events are past are dropped. Mixed clauses keep
    future times and undated wording. Empty leftovers become ''.
    """
    if not text:
        return text
    now = _as_et(now)
    events = list(iter_dated_events(text, now))
    if not events:
        return text
    past_spans = [(a, b) for a, b, when in events if when <= now]
    if not past_spans:
        return text
    # Work clause by clause so a fully-past clause (e.g. "Company-07 intro Mon 1 PM ET")
    # drops as a unit, while mixed clauses only lose the past time tokens.
    parts = re.split(_CLAUSE_SPLIT, text)
    rebuilt: list[str] = []
    offset = 0
    for part in parts:
        start, end = offset, offset + len(part)
        offset = end
        if part in {",", ";"}:
            rebuilt.append(part)
            continue
        clause_events = [(a, b, when) for a, b, when in events if start <= a < end]
        if not clause_events:
            rebuilt.append(part)
            continue
        if all(when <= now for _a, _b, when in clause_events):
            # Keep a leading "Label:" so later remaining clauses stay attached.
            pref = re.match(r"^(.+?):(?!\d)\s*", part)
            if pref and not any(True for _ in iter_dated_events(pref.group(1), now)):
                rebuilt.append(pref.group(1).strip() + ": ")
            else:
                rebuilt.append("")
            continue
        # Mixed: blank only the past time tokens inside this clause (local indexes).
        local = part
        for a, b, when in sorted(clause_events, key=lambda x: -x[0]):
            if when <= now:
                local = local[: a - start] + local[b - start:]
        local = re.sub(r"\s+\s+", " ", local)
        local = re.sub(r"\b(?:and|or)\s+(?:and|or)\b", "and", local, flags=re.I)
        local = re.sub(r"^(?:\s*(?:and|or)\s+)+", "", local, flags=re.I)
        local = re.sub(r"(?:\s*(?:and|or)\s*)+$", "", local, flags=re.I)
        rebuilt.append(local.strip(" ,;/-"))
    out = "".join(rebuilt)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r",\s*,+", ", ", out)
    out = re.sub(r";\s*;+", "; ", out)
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+\.", ".", out)
    out = re.sub(r":\s*[,;]\s*", ": ", out)
    out = re.sub(r":\s+(?:and\s+)+", ": ", out)
    out = re.sub(r"\s+and\s+(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b", r" \1", out, flags=re.I)
    out = re.sub(r"\(\s*\)", "", out)
    out = out.strip(" ,;:-")
    if out.endswith(":"):
        out = ""
    return out.strip()


def upcoming_next_items(items: list, now: dt.datetime, meetings: list | None = None) -> list[str]:
    """Keep next-outcome lines that still have upcoming or undated work.

    Interview/meeting slots must be backed by an active upcoming row in
    MEETINGS.tsv (canceled or declined rows do not count). Unbacked slots
    such as a stale "Company-10 Wed 1:30 PM ET" are dropped.
    """
    out = []
    for raw in items or []:
        kept = filter_past_dated_events(str(raw), now)
        if meetings is not None:
            kept = strip_unbacked_meeting_slots(kept, meetings, now)
        if kept:
            out.append(kept)
    return out



_INACTIVE_MEETING_RX = re.compile(
    r"\b(canceled|cancelled|declined_by_guest|declined-by-guest|declined|paused|postponed)\b", re.I
)
GMAIL_CANCEL_REFRESH = os.environ.get("RESULTS_GMAIL_CANCEL_REFRESH", "1") != "0"


def apply_meeting_cancellations(meetings: list[dict], queue: Path | None = None,
                                now: dt.datetime | None = None, live: bool = False) -> list[dict]:
    """Mark meetings inactive when Gmail or state/meeting_cancellations.json says canceled or paused.

    live=True first refreshes the state file from Gmail with the Mini's read-only gmail_read.py.
    A failed Gmail read keeps the existing state file entries.
    """
    try:
        import meeting_cancellations as mc
    except Exception:
        return meetings
    queue = Path(queue or Q)
    if live and GMAIL_CANCEL_REFRESH:
        try:
            mc.refresh(queue, now=_as_et(now), meetings=meetings)
        except Exception:
            pass
    entries = mc.load(queue)
    if not entries:
        return meetings
    out = []
    for row in meetings:
        hit = mc.is_canceled(row, entries)
        if hit:
            row = dict(row, active=False, canceled_by=hit.get("gmail_id") or hit.get("source") or "")
        out.append(row)
    return out
_MEETING_HINT_RX = re.compile(
    r"\b(interview|call|intro|screen|chat|meeting|pod(?:cast)?|sync|standup)\b", re.I
)
_SEND_HINT_RX = re.compile(
    r"\b(emails? are scheduled|email is scheduled|sends?\b|send window|proposal)\b", re.I
)
_PERSONAL_MEETING_RX = re.compile(r"\b(gym|unavailable|busy block|focus time)\b", re.I)
# Daily budget is ~15% of the weekly Grok allowance, with about 20% held in reserve.
GROK_DAILY_BUDGET_PCT = 15.0
GROK_RESERVE_PCT = 20.0


def load_meetings(queue: Path | None = None) -> list[dict]:
    """Parse ~/agent-queue/MEETINGS.tsv (start_iso, end_iso, title)."""
    queue = Path(queue or Q)
    path = queue / "MEETINGS.tsv"
    if not path.is_file():
        alt = queue / "meetings.tsv"
        path = alt if alt.is_file() else path
    rows: list[dict] = []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        if parts[0].strip().lower() in {"start_iso", "start"}:
            continue
        try:
            start = dt.datetime.fromisoformat(parts[0].strip().replace("Z", "+00:00"))
            end = dt.datetime.fromisoformat(parts[1].strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=ET)
        if end.tzinfo is None:
            end = end.replace(tzinfo=ET)
        title = "\t".join(parts[2:]).strip()
        rows.append({"start": _as_et(start), "end": _as_et(end), "title": title, "active": meeting_is_active(title)})
    return rows


def meeting_is_active(title: str) -> bool:
    return not _INACTIVE_MEETING_RX.search(title or "")


def _meeting_short_title(title: str) -> str:
    cut = re.split(r"\s+\||\s+(?:CANCELED|CANCELLED|DECLINED)", title or "", maxsplit=1, flags=re.I)[0]
    cut = cut.split(";", 1)[0].strip()          # drop internal notes after ';'
    cut = re.sub(r"\s*\(?(?:Zoom|Meet|link)?:?\s*https?://\S+", "", cut, flags=re.I).strip()  # no join links/passcodes
    cut = _safe_cut(cut, 140)
    if cut.count("(") > cut.count(")"):
        cut += ")"
    return re.sub(r"\s*\(\s*\)", "", cut)


def format_meeting_slot(row: dict) -> str:
    start = _as_et(row["start"])
    return f"{_meeting_short_title(row.get('title') or 'Meeting')} {start:%a %-I:%M %p} ET"


def upcoming_verified_meetings(now: dt.datetime, meetings: list[dict] | None = None,
                               queue: Path | None = None, limit: int = 5,
                               horizon_hours: float | None = None) -> list[dict]:
    """Active upcoming meetings from MEETINGS.tsv, skipping gym/unavailable blocks."""
    now = _as_et(now)
    rows = list(meetings) if meetings is not None else load_meetings(queue)
    out = []
    for row in sorted(rows, key=lambda r: r["start"]):
        if not row.get("active", meeting_is_active(row.get("title") or "")):
            continue
        if _PERSONAL_MEETING_RX.search(row.get("title") or ""):
            continue
        if row["end"] <= now:
            continue
        if horizon_hours is not None and row["start"] > now + dt.timedelta(hours=horizon_hours):
            continue
        out.append(row)
        if len(out) >= limit:
            break
    return out



def _extend_span_with_name(text: str, start: int, end: int) -> tuple[int, int]:
    """Include the person/company name immediately before a meeting time so it does not dangle."""
    prefix = text[:start]
    m = re.search(r"(?:,\s*|\band\s+|:\s+)(?P<name>[^,:;]{1,80}?)\s*$", prefix)
    if m:
        name = m.group("name").strip()
        if name and len(name) <= 80:
            return m.start("name"), end
    m = re.search(r"^(?P<name>[A-Z][^,:;]{0,80}?)\s*$", prefix)
    if m and m.group("name").strip():
        return m.start("name"), end
    return start, end


def _slot_backed(when: dt.datetime, name_hint: str, meetings: list[dict]) -> bool:
    """True when an active MEETINGS.tsv row matches this time (and name, if given)."""
    hint = re.sub(r"\s+", " ", (name_hint or "").strip().lower())
    hint_tokens = [t for t in re.findall(r"[a-z0-9]{3,}", hint) if t not in {
        "mon", "tue", "wed", "thu", "fri", "sat", "sun", "the", "and", "with", "call",
        "intro", "chat", "for", "pm", "am",
    }]
    for row in meetings:
        if not row.get("active", meeting_is_active(row.get("title") or "")):
            continue
        start = _as_et(row["start"])
        if start.date() != when.date():
            continue
        if abs((start - when).total_seconds()) > 15 * 60:
            continue
        title = (row.get("title") or "").lower()
        if hint_tokens and not any(tok in title for tok in hint_tokens):
            continue
        return True
    return False


def strip_unbacked_meeting_slots(text: str, meetings: list[dict], now: dt.datetime) -> str:
    """Drop interview/meeting times that are not an active upcoming MEETINGS.tsv row."""
    if not text:
        return text
    now = _as_et(now)
    if _SEND_HINT_RX.search(text) and not _MEETING_HINT_RX.search(text):
        return text
    events = list(iter_dated_events(text, now))
    if not events:
        return text
    drop_spans = []
    for start, end, when in events:
        if when <= now:
            continue
        prefix = text[max(0, start - 48):start]
        clause = prefix + text[start:end]
        if _SEND_HINT_RX.search(clause) and not _MEETING_HINT_RX.search(clause):
            continue
        looks_like_meeting = bool(_MEETING_HINT_RX.search(text) or _MEETING_HINT_RX.search(clause)
                                  or re.search(r"\b[A-Z][A-Za-z0-9&.]{2,}\b", prefix))
        if not looks_like_meeting:
            continue
        if _slot_backed(when, prefix, meetings):
            continue
        drop_spans.append(_extend_span_with_name(text, start, end))
    if not drop_spans:
        return text
    # Reuse past-event cleanup by blanking unbacked spans, then running the same tidy-up
    # as filter_past_dated_events via a second pass over clauses.
    chars = list(text)
    for a, b in drop_spans:
        for i in range(a, b):
            chars[i] = "\0"
    marked = "".join(chars)
    # Treat the nulled times as already removed, then tidy like a past-event strip.
    interim = marked.replace("\0", "")
    # Build a fake "all remaining dated events are in the future" tidy by going through
    # filter_past_dated_events is not enough; apply the same clause tidy here.
    parts = re.split(_CLAUSE_SPLIT, interim)
    rebuilt = []
    for part in parts:
        if part in {",", ";"}:
            rebuilt.append(part)
            continue
        local = re.sub(r"\s+\s+", " ", part)
        local = re.sub(r"\b(?:and|or)\s+(?:and|or)\b", "and", local, flags=re.I)
        local = re.sub(r"^(?:\s*(?:and|or)\s+)+", "", local, flags=re.I)
        local = re.sub(r"(?:\s*(?:and|or)\s*)+$", "", local, flags=re.I)
        rebuilt.append(local.strip(" ,;/-"))
    out = "".join(rebuilt)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r",\s*,+", ", ", out)
    out = re.sub(r";\s*;+", "; ", out)
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+\.", ".", out)
    out = re.sub(r":\s*[,;]\s*", ": ", out)
    out = re.sub(r":\s+(?:and\s+)+", ": ", out)
    out = re.sub(r"\s+and\s+(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b", r" \1", out, flags=re.I)
    out = re.sub(r"\(\s*\)", "", out)
    out = out.strip(" ,;:-")
    if out.endswith(":"):
        out = ""
    return out.strip()


def merge_verified_meetings(next_items: list[str], meetings: list[dict], now: dt.datetime,
                            limit: int = 8, horizon_hours: float = 72) -> list[str]:
    """Attach verified upcoming MEETINGS.tsv slots (next 72 h, up to 8) to the interview next item."""
    upcoming = upcoming_verified_meetings(now, meetings, limit=limit, horizon_hours=horizon_hours)
    if not upcoming:
        upcoming = upcoming_verified_meetings(now, meetings, limit=4)
    if not upcoming:
        return list(next_items or [])
    label = "Upcoming meetings (from MEETINGS.tsv): " + ", ".join(format_meeting_slot(r) for r in upcoming) + "."
    out = list(next_items or [])
    for i, n in enumerate(out):
        if re.search(r"interview|take-home|offer", n, re.I):
            # Avoid restating slots already present.
            already = n
            extra = [format_meeting_slot(r) for r in upcoming if format_meeting_slot(r) not in already]
            if extra:
                if n.rstrip().endswith("."):
                    n = n.rstrip()[:-1]
                join = "; " if n and not n.endswith(":") else " "
                if n.lower().startswith("convert interviews") or "interview" in n.lower():
                    out[i] = (n + join + "Upcoming: " + ", ".join(extra) + ".").replace("  ", " ")
                else:
                    out[i] = n + join + ", ".join(extra) + "."
            return out
    return [label] + out


def grok_pace_lines(queue: Path | None = None, now: dt.datetime | None = None) -> list[str]:
    """Daily pace computed from the real readings in state/grok_usage.csv (the single source), stated next to
    the fixed budget so the two never disagree silently. Empty list when there are fewer than two readings."""
    import grok_budget as gb
    p = gb.pace(Path(queue or Q), GROK_RESERVE_PCT)
    if not p:
        return []
    avg, pct, days, start, last_rate = p["avg_pct_per_day"], p["pct"], p["days"], p["cycle_start"].astimezone(ET), p["last_pct_per_day"]
    last_part = "" if last_rate is None else f" Last interval: {last_rate:.1f}%/day ({p['last_delta']:+.1f} points in {p['last_hours']:.0f} h)."
    usable = 100.0 - GROK_RESERVE_PCT
    sustain = usable / 7.0
    verdict = f"cycle average {avg:.1f}%/day is {'above' if avg > GROK_DAILY_BUDGET_PCT else 'under'} the {GROK_DAILY_BUDGET_PCT:.0f}% budget"
    if last_rate is not None:
        verdict += f", last interval {last_rate:.1f}%/day is {'above' if last_rate > GROK_DAILY_BUDGET_PCT else 'under'} it"
    return [
        f"Grok pace (measured from state/grok_usage.csv): {avg:.1f}%/day average since the {start:%a %b %-d %-I:%M %p} ET reset "
        f"({pct:.1f}% in {days:.1f} days).{last_part}",
        f"Grok budget check: ~{GROK_DAILY_BUDGET_PCT:.0f}%/day is a target and ~{GROK_RESERVE_PCT:.0f}% reserve leaves {sustain:.1f}%/day sustainable over 7 days. "
        f"I found no ~10%/day setting in Mini rules or tools. The measured pace is the right number: {verdict}.",
    ]


def grok_usage_line(queue: Path | None = None, now: dt.datetime | None = None) -> str:
    """Latest verified Grok weekly usage vs the ~15%/day budget, or a no-snapshot note.

    Never invents a percentage. A sample taken before a later weekly reset is
    not a current figure.
    """
    now = _as_et(now)
    budget = (
        f"daily budget ~{GROK_DAILY_BUDGET_PCT:.0f}% of weekly, "
        f"~{GROK_RESERVE_PCT:.0f}% reserve"
    )
    try:
        import grok_budget as gb
        rows = gb.usage_rows(Path(queue or Q))
        parse = gb.parse_time
    except Exception:
        rows = []
        parse = lambda s: None
        # Fall back to reading the CSV directly if grok_budget cannot be imported.
        path = Path(queue or Q) / "state" / "grok_usage.csv"
        try:
            import csv
            with path.open(encoding="utf-8") as fh:
                rows = [r for r in csv.DictReader(fh) if r.get("weekly_pct")]
        except OSError:
            rows = []
        def parse(s):
            try:
                t = dt.datetime.fromisoformat(str(s or "").replace("Z", "+00:00"))
            except ValueError:
                return None
            return t if t.tzinfo else t.replace(tzinfo=ET)

    if not rows:
        return f"Grok usage: no fresh usage snapshot on the Mini ({budget})."
    last = rows[-1]
    try:
        pct = float(last.get("weekly_pct"))
    except (TypeError, ValueError):
        return f"Grok usage: no fresh usage snapshot on the Mini ({budget})."
    measured = parse(last.get("ts_et"))
    reset = parse(last.get("reset_at"))
    measured_et = _as_et(measured) if measured is not None else None
    reset_et = _as_et(reset) if reset is not None else None
    stale = False
    if reset_et is not None and (measured_et is None or (reset_et > measured_et and reset_et <= now)):
        stale = True
    if not stale and measured_et is not None and (now - measured_et) > dt.timedelta(hours=36):
        stale = True
    if stale or measured_et is None:
        when = measured_et.strftime("%a %b %-d %-I:%M %p ET") if measured_et else "unknown time"
        reset_s = reset_et.strftime("%a %b %-d %-I:%M %p ET") if reset_et else "unknown time"
        return (
            f"Grok usage: no fresh usage snapshot on the Mini "
            f"(last reading {pct:g}% of weekly as of {when}"
            + (f"; weekly limit reset {reset_s}" if reset_et is not None else "")
            + f"; {budget})."
        )
    stamp = measured_et.strftime("%a %b %-d %-I:%M %p ET")
    reset_note = (f", resets {reset_et.strftime('%a %b %-d %-I:%M %p ET')}" if reset_et is not None else "")
    return f"Grok usage: {pct:g}% of weekly allowance as of {stamp}{reset_note} ({budget})."


def known_results_doc_url(md: Path, title: str | None = None, log: Path | None = None) -> str:
    """Return a previously saved Drive Doc URL for this markdown, if any."""
    md = Path(md)
    side = results_url_path(md)
    if side.is_file():
        try:
            for line in side.read_text(encoding="utf-8").splitlines():
                if line.lower().startswith("url:"):
                    url = line.split(":", 1)[1].strip()
                    if url.startswith("http"):
                        return url
        except OSError:
            pass
    try:
        doc_id = lookup_upload(md, path=log, title=title)
    except Exception:
        doc_id = None
    if doc_id:
        return f"https://docs.google.com/document/d/{doc_id}/edit"
    return ""


def insert_drive_url_line(lines, url: str) -> list[str]:
    rows = list(lines if not isinstance(lines, str) else lines.split("\n"))
    if rows and rows[-1] == "":
        rows = rows[:-1]
    if not url:
        return rows
    line = f"Drive Doc: {url}"
    for i, r in enumerate(rows):
        if r.startswith("Drive Doc:"):
            rows[i] = line
            return rows
    for i, r in enumerate(rows):
        if r.startswith("Window:"):
            rows.insert(i + 1, line)
            return rows
    rows.insert(1 if rows else 0, line)
    return rows


def ensure_drive_url_in_markdown(md: Path, url: str) -> bool:
    """Insert or update a Drive Doc URL line in the local markdown. Returns True if changed."""
    if not url:
        return False
    md = Path(md)
    try:
        text = md.read_text(encoding="utf-8")
    except OSError:
        return False
    new = "\n".join(insert_drive_url_line(text, url))
    if not new.endswith("\n"):
        new += "\n"
    if new == text:
        return False
    md.write_text(new, encoding="utf-8")
    return True


def format_send_window(times: list[dt.datetime]) -> str:
    """Human window in ET. A single timestamp is not printed as 'X to X'."""
    if not times:
        return ""
    aware = [_as_et(t) for t in times]
    a, b = min(aware), max(aware)
    if a.replace(second=0, microsecond=0) == b.replace(second=0, microsecond=0):
        return f"{a:%a %-I:%M %p} ET"
    if a.date() == b.date():
        return f"{a:%a %-I:%M %p} to {b:%-I:%M %p} ET"
    return f"{a:%a %-I:%M %p} to {b:%a %-I:%M %p} ET"


def format_scheduled_email_line(send: dict) -> str:
    """Singular/plural scheduled-email summary. Empty when no future sends remain."""
    n = int(send.get("count") or 0)
    if n <= 0:
        return ""
    noun = "email is" if n == 1 else "emails are"
    window = (send.get("window") or "").strip()
    jobs = " and ".join(j for j in (send.get("jobs") or []) if j)
    line = f"{n} {noun} scheduled"
    if window:
        line += f" {window}"
    if jobs:
        line += f" ({jobs})"
    return line.rstrip(".") + "."


def _job_label_for(row: dict) -> str:
    task = (row.get("task") or row.get("job") or row.get("label") or "").strip()
    if task in _TASK_JOB_LABELS:
        return _TASK_JOB_LABELS[task]
    if task.startswith("com."):
        return task
    return task


def _tsv_rows(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    if not lines:
        return []
    hdr = lines[0].split("\t")
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.split("\t")
        rows.append({hdr[i]: (parts[i] if i < len(parts) else "") for i in range(len(hdr))})
    return rows


def _sent_ledger_keys(queue: Path) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for r in _tsv_rows(queue / "sent-ledger.tsv"):
        status = (r.get("status") or "").strip().casefold()
        if status and status not in {"sent", "already-in-sent"}:
            continue
        to = (r.get("to_norm") or r.get("to") or "").strip().lower()
        subj = (r.get("subject_norm") or r.get("subject") or "").strip().lower()
        mid = (r.get("gmail_message_id") or "").strip()
        if to:
            keys.add((to, subj))
            if mid:
                keys.add((to, mid))
    return keys


def _row_already_sent(row: dict, sent_keys: set[tuple[str, str]]) -> bool:
    status = (row.get("status") or "").strip().casefold()
    if status in _DONE_SEND_STATUSES or status.startswith("sent"):
        return True
    mid = (row.get("gmail_message_id") or "").strip()
    if mid:
        return True
    tos = [p.strip().lower() for p in re.split(r"[;,]", row.get("to") or "") if p.strip()]
    subj = (row.get("subject") or "").strip().lower()
    for to in tos:
        if (to, subj) in sent_keys or (to, mid) in sent_keys:
            return True
    return False


def _row_send_at(row: dict, parse) -> dt.datetime | None:
    raw = row.get("send_at_et") or row.get("send_at") or ""
    when = parse(raw) if parse else None
    return _as_et(when) if when is not None else None


def scheduled_send_jobs(now: dt.datetime | None = None, queue: Path | None = None) -> dict:
    """Count still-future scheduled sends from send-queue.tsv (and live manifests).

    Already-sent rows, rows in sent-ledger.tsv, and rows whose send_at has
    already passed (America/Detroit) are excluded. Job names are taken from
    the remaining rows, not hard-coded when a job has nothing left to send.
    """
    now = _as_et(now)
    queue = Path(queue or Q)
    try:
        import send_queue as sq
        parse = sq.parse_et
    except Exception:
        def parse(s, _fmt=("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S")):  # noqa: ANN001
            raw = (s or "").strip()
            for fmt in _fmt:
                try:
                    when = dt.datetime.strptime(raw, fmt)
                except ValueError:
                    continue
                return _as_et(when)
            return None
    seen: set[tuple[str, str, str]] = set()
    rows: list[dict] = []

    def add(row: dict | None) -> None:
        if not row:
            return
        key = (
            (row.get("to") or "").strip().lower(),
            (row.get("subject") or "").strip().lower(),
            (row.get("send_at_et") or row.get("send_at") or "").strip(),
        )
        if key in seen:
            return
        seen.add(key)
        rows.append(row)

    for row in _tsv_rows(queue / "send-queue.tsv"):
        add(row)
    try:
        import mon1130_top10_send as top
        for row in list(top.planned_rows() or []):
            add(row)
    except Exception:
        pass
    try:
        import bamboo_amanda_send as bamboo
        add(bamboo.queue_row())
    except Exception:
        pass

    sent_keys = _sent_ledger_keys(queue)
    future: list[dict] = []
    times: list[dt.datetime] = []
    jobs: list[str] = []
    for row in rows:
        if _row_already_sent(row, sent_keys):
            continue
        status = (row.get("status") or "").strip().casefold()
        if status and status not in _ACTIVE_SEND_STATUSES:
            continue
        when = _row_send_at(row, parse)
        if when is None or when <= now:
            continue
        future.append(row)
        times.append(when)
        label = _job_label_for(row)
        if label and label not in jobs:
            jobs.append(label)
    return {"count": len(future), "window": format_send_window(times), "jobs": jobs, "rows": future}


def results_url_path(md: Path) -> Path:
    """Sidecar path for a results Drive Doc URL under reports/."""
    md = Path(md)
    m = re.match(r"(daily|weekly)-results-(\d{8})\.md$", md.name)
    if m:
        return md.parent / f"results-{m.group(2)}.url"
    return md.with_suffix(".url")


def persist_results_doc_url(md: Path, url: str, *, title: str = "", doc_id: str = "",
                            folder_url: str = "", ts: str = "", ok: bool | None = None,
                            reports_dir: Path | None = None) -> Path | None:
    """Write reports/results-YYYYMMDD.url and results-report-latest-url.txt. Never rewrites the markdown."""
    if not url:
        return None
    md = Path(md)
    path = results_url_path(md)
    if reports_dir is not None:
        path = Path(reports_dir) / path.name
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = ts or _as_et(None).strftime("%Y-%m-%d %H:%M:%S ET")
    lines = [
        f"generated_at: {ts}",
        f"url: {url}",
        f"title: {title}",
        f"id: {doc_id}",
        f"folder_url: {folder_url}",
        f"local_markdown: {md}",
    ]
    if ok is not None:
        lines.append(f"ok: {str(ok).lower()}")
    body = "\n".join(lines) + "\n"
    tmp = path.with_suffix(".url.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)
    latest = path.parent / "results-report-latest-url.txt"
    latest_tmp = latest.with_suffix(".tmp")
    latest_tmp.write_text(body, encoding="utf-8")
    latest_tmp.replace(latest)
    return path


def _http_check(host_or_url: str, checker=None) -> dict:
    url = host_or_url if host_or_url.lower().startswith("http") else f"https://{host_or_url}"
    fn = checker or live_check
    try:
        return fn(url)
    except Exception as e:
        return {"url": url, "ok": False, "status": 0, "detail": type(e).__name__}


def _has_measured_before_after(text: str) -> bool:
    sizes = _MEASURED_SIZE_RX.findall(text or "")
    return len(sizes) >= 2


def _rewrite_pr_claim(text: str, prs: dict) -> str:
    """Replace draft/open wording with live gh state when we have it. No invented size wins."""
    if not text:
        return text
    out = text
    for m in _PR_RX.finditer(text):
        if m.group(3):
            owner, repo, num = m.group(1), m.group(2), int(m.group(3))
            key = f"{owner}/{repo}#{num}"
        else:
            num = int(m.group("num"))
            repo = (m.group("repo") or "").strip() or ("SafeDose" if re.search(r"safedose", text, re.I) else "")
            if not repo:
                continue
            key = f"rodneyg/{repo}#{num}" if "/" not in repo else f"{repo}#{num}"
        info = prs.get(key) or prs.get(f"#{num}")
        if not info:
            continue
        if info["state"] == "MERGED" and not info.get("is_draft"):
            extra = [x for x in (info.get("sha"), info.get("merged_et")) if x]
            ev = "merged" + (f" ({', '.join(extra)})" if extra else "")
            out = re.sub(
                r"\b(?:is )?an? draft\b|\bas a draft\b|\bdraft PR\b|\bnot (?:yet )?merged\b|\bdraft\b",
                ev, out, flags=re.I,
            )
    if _BUNDLE_WIN_RX.search(out) and not _has_measured_before_after(out):
        out = _BUNDLE_WIN_RX.sub("bundle size was not measured before and after, so no size win is claimed", out)
    return out


def _collect_pr_refs(*blobs: str, lookup=None) -> dict:
    lookup = lookup or github_pr_state
    found = {}
    for blob in blobs:
        for m in _PR_RX.finditer(blob or ""):
            if m.group(3):
                repo, num = f"{m.group(1)}/{m.group(2)}", int(m.group(3))
            else:
                num = int(m.group("num"))
                name = (m.group("repo") or "").strip() or ("SafeDose" if re.search(r"safedose", blob or "", re.I) else "")
                if not name:
                    continue
                repo = name if "/" in name else f"rodneyg/{name}"
            key = f"{repo}#{num}"
            if key in found:
                continue
            info = lookup(repo, num)
            if info:
                found[key] = info
                found[f"#{num}"] = info
    return found


def _usage_counts(state) -> dict[str, int]:
    usage = (state or {}).get("usage") or {}
    return {str(k).lower(): int(v) for k, v in dict(usage).items()}


def _rewrite_application_counts(text: str, counts: dict[str, int]) -> str:
    if not text or not counts:
        return text
    out = text
    # "Mesh has 3 receipts/applications" -> actual count from load_usage
    def repl(m):
        name = m.group(1)
        key = name.lower()
        n = counts.get(key)
        if n is None:
            return m.group(0)
        kind = "applications"
        cap = "at the cap" if n == 2 else ("over the cap" if n > 2 else "under the cap")
        return f"{name} has {n} {kind} ({cap}; counted by URL, then company plus role)"
    out = re.sub(
        r"\b([A-Z][A-Za-z0-9&']*(?:[ -][A-Z][A-Za-z0-9&']*)*)\s+has\s+(\d+)\s+(?:unique\s+)?(?:Gmail\s+)?(?:receipts?|applications?)\b",
        repl, out)
    out = re.sub(r"\s*\(possible 2-per-company breach\)", "", out, flags=re.I)
    return out


def _stale_unverified(text: str) -> bool:
    if not text:
        return False
    if _LILLIE_RX.search(text) and not re.search(r"\bverified\b", text, re.I):
        return True
    if _OWES_RX.search(text) and not re.search(r"\bsent\b.{0,40}Nov 25|\bwent out Nov 25\b", text, re.I):
        return True
    return False


def _live_hosts_in(text: str, checker=None, cache=None) -> dict:
    cache = cache if cache is not None else {}
    for m in _HOST_RX.finditer(text or ""):
        host = m.group(1).lower().rstrip(".")
        if host in {"gmail.com", "github.com", "docs.google.com", "example.com"}:
            continue
        if host not in cache:
            cache[host] = _http_check(host, checker)
    return cache


def _host_is_live(res: dict | None) -> bool:
    if not res:
        return False
    try:
        status = int(res.get("status") or 0)
    except (TypeError, ValueError):
        status = 0
    return bool(res.get("ok") and status in _LIVE_STATUS_OK) or bool(res.get("ok") and 200 <= status < 400)


def _strip_live_health_claims(text: str, checks: dict) -> str | None:
    """Drop passing health checks from blocker/Next wording. None means drop the line."""
    if not text:
        return text
    if not any(_host_is_live(res) and host.lower() in text.lower() for host, res in checks.items()):
        # Still strip a bare "returns 200" health check even if the host key is absent,
        # when any live check passed and the line is clearly a health confirmation.
        if any(_host_is_live(res) for res in checks.values()) and (
            _HEALTH_OK_RX.search(text) or _DNS_FAIL_RX.search(text)
        ):
            pass
        else:
            return text
    out = text
    out = re.sub(
        r"(?:;|,)?\s*[^;,]*(?:does not resolve(?:\s*\(DNS\))?|domain down:[^;,]*|TLS fails|fix DNS first)[^;,]*",
        "",
        out,
        flags=re.I,
    )
    out = re.sub(
        r"(?:;|,)?\s*[^;,]*?(?:[A-Za-z0-9.-]+\s+)?(?:returns?\s+(?:200|201|202|204|301|302|303|307|308)|is live|loads(?:\s+ok)?|HTTP\s*200)\.?",
        "",
        out,
        flags=re.I,
    )
    out = re.sub(r"\s{2,}", " ", out)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r"[,;]\s*$", "", out)
    out = out.strip(" ,;:-")
    prefix = re.match(r"^\((?:open from weekly audit[^)]*)\)\s*", out, re.I)
    body = out[prefix.end():] if prefix else out
    residual = _HEALTH_OK_RX.sub("", body).strip(" ,;:-")
    if not body or not residual:
        return None
    return out


def _rewrite_blocked_host(text: str, checks: dict) -> str | None:
    """Update or drop blocked host claims after a live HTTP check. None means drop the line.

    A passing/live health check (HTTP 200 or other success) is never reported as a
    blocker or as a Next action.
    """
    if not text:
        return text
    if any(_host_is_live(res) for res in checks.values()):
        return _strip_live_health_claims(text, checks)
    return text


def _refresh_daily_claims_core(data: dict, *, checker=None, usage_state=None, pr_lookup=None,
                         sends=None, live: bool = True, now: dt.datetime | None = None) -> dict:
    """Re-read evidence for daily claims. Does not invent facts or change weekly JSON on disk."""
    data = dict(data)
    now = _as_et(now)
    blobs = []
    for x in data.get("items") or []:
        blobs.extend(str(x.get(k) or "") for k in ("what", "now", "evidence", "remaining", "short"))
    for f in data.get("failures") or []:
        blobs.append(str(f))
    for n in data.get("next") or []:
        blobs.append(str(n))
    for p in data.get("products_detail") or []:
        blobs.extend(str(p.get(k) or "") for k in ("in_users_hands", "advanced", "next", "product"))
    for b in data.get("binding_constraint_lines") or []:
        blobs.append(str(b))
    combined = "\n".join(blobs)
    if pr_lookup is not None:
        prs = _collect_pr_refs(combined, lookup=pr_lookup)
    elif live:
        prs = _collect_pr_refs(combined, lookup=github_pr_state)
    else:
        prs = {}
    checks = {}
    if live or checker:
        _live_hosts_in(combined, checker, checks)

    if usage_state is not None:
        counts = _usage_counts(usage_state)
    elif live:
        try:
            counts = _usage_counts(application_usage(Path(data.get("queue") or Q), include_pending=False))
        except Exception:
            counts = {}
    else:
        counts = {}

    def fix_text(s: str, *, may_drop=False) -> str | None:
        if not s:
            return s
        if _stale_unverified(s):
            return None if may_drop else ""
        s = _rewrite_pr_claim(s, prs)
        s = _rewrite_application_counts(s, counts)
        s = _rewrite_blocked_host(s, checks) if checks else s
        return s

    items = []
    for x in data.get("items") or []:
        y = dict(x)
        drop = False
        for k in ("what", "now", "remaining", "short", "evidence"):
            if y.get(k):
                nv = fix_text(str(y[k]), may_drop=False)
                if nv is None:
                    drop = True
                    break
                y[k] = nv
        if not drop:
            joined = " ".join(str(y.get(k) or "") for k in ("what", "now", "short", "evidence"))
            for info in prs.values():
                if info.get("state") == "MERGED" and not info.get("is_draft") and (
                    f"#{info.get('number')}" in joined or str(info.get("number")) in joined
                ):
                    extra = [x for x in (info.get("sha"), info.get("merged_et")) if x]
                    ev = "merged" + (f" ({', '.join(extra)})" if extra else "")
                    for k in ("what", "now", "remaining", "short"):
                        if y.get(k):
                            y[k] = re.sub(r"\bdraft\b", ev, str(y[k]), flags=re.I)
                    break
            items.append(y)
    data["items"] = items

    failures = []
    for f in data.get("failures") or []:
        nv = fix_text(str(f), may_drop=True)
        if nv:
            failures.append(nv)
    # If Mesh was miscounted, make sure Eliza is named when it is the real 3-application breach
    fail_blob = " ".join(failures).lower()
    if counts.get("eliza", 0) >= 3 and "eliza" not in fail_blob:
        n = counts["eliza"]
        failures.append(f"Eliza has {n} applications (over the cap; counted by URL, then company plus role).")
    data["failures"] = failures

    nxt = []
    for n in data.get("next") or []:
        nv = fix_text(str(n), may_drop=True)
        if nv:
            nxt.append(nv)
    meetings = apply_meeting_cancellations(
        load_meetings(Path(data.get("queue") or Q)), Path(data.get("queue") or Q), now, live=live)
    nxt = upcoming_next_items(nxt, now, meetings=meetings)
    nxt = merge_verified_meetings(nxt, meetings, now)
    if sends is not None:
        send = sends
    elif live:
        try:
            send = scheduled_send_jobs(now=now, queue=Path(data.get("queue") or Q))
        except Exception:
            send = {"count": 0}
    else:
        send = {"count": 0}
    line = format_scheduled_email_line(send)
    if line:
        # replace a Docomomo send claim with the current scheduled-email summary
        replaced = False
        out_n = []
        for n in nxt:
            if re.search(r"Docomomo", n, re.I) and re.search(
                r"sends Mon|proposal send|Docomomo \$[0-9,]+ proposal|including the Docomomo", n, re.I
            ):
                rest = re.sub(
                    r"(?:the )?Docomomo \$[0-9,]+ proposal(?: sends Mon[^,.]*)?[,.]?\s*",
                    "", n, flags=re.I,
                )
                rest = re.sub(r"^First revenue:\s*", "", rest, flags=re.I)
                rest = re.sub(r"^Sends\s*(?:\([^)]*\))?[.,]?\s*", "", rest, flags=re.I)
                rest = re.sub(r"^and\s+", "", rest, flags=re.I).strip(" ;,.")
                if rest:
                    rest = rest[0].upper() + rest[1:]
                rows = send.get("rows")
                include = True if rows is None else any(
                    "docomomo" in " ".join(str(r.get(k) or "") for k in ("to", "task", "subject")).lower()
                    for r in rows
                )
                n = line.rstrip(".")
                if include:
                    n += ", including the Docomomo proposal"
                if rest:
                    n += ". " + rest
                n = n.rstrip(".") + "."
                replaced = True
            out_n.append(n)
        nxt = out_n
        if not replaced:
            nxt.append(line)
    data["next"] = nxt

    details = []
    for p in data.get("products_detail") or []:
        q = dict(p)
        for k in ("in_users_hands", "advanced", "next"):
            if q.get(k):
                nv = fix_text(str(q[k]), may_drop=(k == "next"))
                if k == "next" and not nv:
                    q[k] = "none set"
                else:
                    q[k] = nv or q[k]
        nxt = str(q.get("next") or "")
        if nxt and (_HEALTH_OK_RX.search(nxt) or _DNS_FAIL_RX.search(nxt)):
            # A live 200 (or leftover DNS-fix wording) is not a Next action.
            cleaned = _strip_live_health_claims(nxt, checks) if checks else nxt
            q["next"] = cleaned or "none set"
            if _HEALTH_OK_RX.search(str(q["next"])) or re.search(r"fix DNS first", str(q["next"]), re.I):
                q["next"] = "none set"
        details.append(q)
    data["products_detail"] = details

    binds = []
    for b in data.get("binding_constraint_lines") or []:
        nv = fix_text(str(b), may_drop=True)
        if nv:
            binds.append(nv)
    if binds or data.get("binding_constraint_lines"):
        data["binding_constraint_lines"] = binds
    return data


_DOCOMOMO_TOKEN = "DOCOMOMO_SENT_TOKEN"
_DOCOMOMO_CLAIM_RX = re.compile(
    r"Docomomo(?: US/MN)? (?P<amt>\$[0-9][0-9,]*) (?P<what>website RFP proposal|RFP proposal|RFP|proposal)"
    r"\s+(?:queued for|scheduled for|scheduled|queued|sends|send)"
    r"(?:\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\s+[0-9]{1,2}:[0-9]{2}\s*[AP]M\s*ET)?"
    r"(?:\s*\((?:not sent|due[^)]*)\))*",
    re.I,
)


def docomomo_sent_info(queue: Path | None = None) -> dict | None:
    """Latest Docomomo send recorded as sent in sent-ledger.tsv (Gmail message id), else None."""
    path = Path(queue or Q) / "sent-ledger.tsv"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    head = lines[0].split("\t")
    idx = {h: i for i, h in enumerate(head)}
    best = None
    for ln in lines[1:]:
        c = ln.split("\t")
        def g(k):
            i = idx.get(k)
            return c[i] if i is not None and i < len(c) else ""
        if g("status").strip().lower() != "sent":
            continue
        if "docomomo" not in (g("to") + " " + g("to_norm") + " " + g("task")).lower():
            continue
        if not g("gmail_message_id").strip():
            continue
        best = {"sent_at_et": g("sent_at_et"), "gmail_message_id": g("gmail_message_id").strip()}
    return best


def _walk_strings(obj, fn, skip=("queue",)):
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, list):
        return [_walk_strings(x, fn) for x in obj]
    if isinstance(obj, dict):
        return {k: (v if k in skip else _walk_strings(v, fn)) for k, v in obj.items()}
    return obj


def _docomomo_sent_phrase(info: dict) -> str:
    try:
        when = dt.datetime.strptime(info["sent_at_et"][:16], "%Y-%m-%d %H:%M")
        stamp = f"{when:%a %b} {when.day} {when.strftime('%-I:%M %p')} ET"
    except (ValueError, KeyError):
        stamp = "per sent-ledger"
    return f"sent {stamp} (Gmail {info['gmail_message_id']}), awaiting a reply"


_PR_COUNT_RX = re.compile(r"^\s*(\d[\d,]*)\s+PRs?\s*$", re.I)


def _weekly_window_label(queue: Path | None = None) -> str:
    wk = latest_weekly(Path(queue or Q))
    w = _s(wk.get("window"))
    m = re.match(r"^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\w+ \d+)(?:\s+[0-9:]+\s*[AP]M)?\s+to\s+(?:\w+\s+)?(\w+ \d+)", w)
    return f"{m.group(1)} to {m.group(2)}" if m else ""


def refresh_daily_claims(data: dict, *, checker=None, usage_state=None, pr_lookup=None,
                         sends=None, live: bool = True, now: dt.datetime | None = None) -> dict:
    """Reconcile sent-ledger facts and label PR windows around the core refresh."""
    queue = Path(data.get("queue") or Q)
    info = docomomo_sent_info(queue)
    d = dict(data)
    if info:
        d = _walk_strings(d, lambda s: _DOCOMOMO_CLAIM_RX.sub(
            lambda m: f"Docomomo RFP ({m.group('amt')}) {_DOCOMOMO_TOKEN}", s))
    out = _refresh_daily_claims_core(d, checker=checker, usage_state=usage_state, pr_lookup=pr_lookup,
                                     sends=sends, live=live, now=now)
    if info:
        phrase = _docomomo_sent_phrase(info)
        out = _walk_strings(out, lambda s: s.replace(_DOCOMOMO_TOKEN, phrase))
    label = _weekly_window_label(queue)
    details = []
    for p in out.get("products_detail") or []:
        q = dict(p)
        m = _PR_COUNT_RX.match(_s(q.get("advanced")))
        if m:
            win = f"weekly audit {label}" if label else "latest weekly audit window"
            q["advanced"] = f"{m.group(1)} PRs merged in the {win} (not today's count)"
        details.append(q)
    if details:
        out["products_detail"] = details
    return out


import csv  # noqa: E402  (t2012u live helpers)
from collections import Counter  # noqa: E402


# ---------------------------------------------------------------------------
# t2012u (Rodney, Dec 3 2026): the daily report must reflect live conditions, not the frozen weekly JSON.
# Before this, PER-PRODUCT STATUS, the failures list and the Next list were copied from
# weekly-results-20261129.json, so Vouch read "store 0.5.3 / upload 0.5.5" after 0.5.5 was published,
# ScreenHawk read 1.0.1 after 1.0.2 was live, and "Phantom TLS fails" kept appearing after the cert was
# issued Nov 29. These helpers re-read the authoritative sources on every run.
# ---------------------------------------------------------------------------
STORE_LISTINGS = (
    {"product": "Vouch", "store": "Chrome Web Store",
     "url": "https://chromewebstore.google.com/detail/vouch/hocjfbgfepbilmkmafcoihjokpklmbkm"},
    {"product": "ScreenHawk", "store": "Chrome Web Store",
     "url": "https://chromewebstore.google.com/detail/screenhawk/leppimoaddibhnikopkcooeaehcifbin"},
)
LIVE_SITES = (
    {"product": "Phantom", "url": "https://phantom.exampleowner.com"},
    {"product": "Vouch site", "url": "https://vouch.exampleowner.com/api/health"},
    {"product": "ScreenHawk site", "url": "https://screenhawk-three.vercel.app"},
)
STORE_STATE = Q / "state" / "store-versions.json"
_MONTHS = {m: i for i, m in enumerate(("January", "February", "March", "April", "May", "June", "July", "August",
                                       "September", "October", "November", "December"), 1)}


def _vkey(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


def cws_listing(url: str, fetch=None, timeout: int = 20) -> dict:
    """Public Chrome Web Store listing: version, updated date, users. Read-only GET."""
    out = {"url": url, "ok": False, "version": "", "updated": "", "users": ""}
    try:
        if fetch is None:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) results_report"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(6_000_000).decode("utf-8", "replace")
        else:
            body = fetch(url)
    except Exception as e:  # noqa: BLE001
        out["error"] = type(e).__name__ + ": " + str(e)[:120]
        return out
    m = re.search(r"Version</div><div[^>]*>([0-9][0-9.]*)", body)
    u = re.search(r"Updated</div><div[^>]*>([A-Z][a-z]+ \d{1,2}, \d{4})", body)
    out.update(ok=bool(m), version=m.group(1) if m else "", updated=u.group(1) if u else "",
               users=parse_cws_users(body))
    return out


_CWS_USERS_RX = re.compile(r">\s*([\d][\d,.]*[KkMm]?\+?)\s+users?\s*<")


def parse_cws_users(body: str) -> str:
    """User badge on a public CWS listing: '5 users', '1,000+ users', '10K users'. Empty when the
    listing shows no badge (new or small listings, e.g. ScreenHawk). Never guessed."""
    n = _CWS_USERS_RX.search(body or "")
    return n.group(1) if n else ""


def users_text(r: dict) -> str:
    """Display text for a store record: the live count, a retained older count, or an honest note."""
    n = _s((r or {}).get("users"))
    if not n:
        return "users not shown on the public listing"
    seen = _s((r or {}).get("users_seen_et"))[:10]
    if (r or {}).get("users_stale") and seen:
        return f"{n} users, last seen {seen}"
    return f"{n} users"


def _updated_date(s: str):
    m = re.match(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", s or "")
    if not m or m.group(1) not in _MONTHS:
        return None
    return dt.date(int(m.group(3)), _MONTHS[m.group(1)], int(m.group(2)))


def live_store_versions(now: dt.datetime | None = None, fetch=None, state_path: Path | None = None,
                        save: bool = True) -> dict:
    """{product: {version, updated, users, url, first_seen_live_et, previous}} from the live listings.
    Persists last-seen versions (state/store-versions.json, overwritten, never deleted) so a version
    change is detected as a release even when nobody files a ticket for it."""
    now = _as_et(now)
    path = Path(state_path or STORE_STATE)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    out = {}
    for s in STORE_LISTINGS:
        lc = cws_listing(s["url"], fetch=fetch)
        for _retry in range(2):  # the user badge is intermittently missing from a good page; re-read before giving up
            if not (lc.get("ok") and not lc.get("users")):
                break
            lc2 = cws_listing(s["url"], fetch=fetch)
            if lc2.get("ok") and lc2.get("users"):
                lc = lc2
        rec = dict(state.get(s["product"]) or {})
        if lc.get("ok"):
            if rec.get("version") != lc["version"]:
                rec["previous"] = rec.get("version") or ""
                rec["first_seen_live_et"] = now.isoformat(timespec="minutes")
            keep = _s(rec.get("users"))
            rec.update(version=lc["version"], updated=lc["updated"], users=lc["users"], url=s["url"],
                       store=s["store"], checked_et=now.isoformat(timespec="minutes"))
            if lc["users"]:
                rec["users_seen_et"] = now.isoformat(timespec="minutes")
                rec["users_stale"] = False
            elif keep:  # this read showed no badge: keep the last good count and say it is older
                rec["users"] = keep
                rec["users_stale"] = True
            state[s["product"]] = rec
        out[s["product"]] = {**rec, "ok": bool(lc.get("ok")), "error": lc.get("error", "")}
    if save:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
        except OSError:
            pass
    return out


def store_release_items(stores: dict, win) -> list[dict]:
    """'product released' items for store versions published inside the report window (listing
    'Updated' date inside the window's dates, or first seen live by the Mini inside the window)."""
    items = []
    for product, r in (stores or {}).items():
        if not r.get("ok") or not r.get("version"):
            continue
        upd = _updated_date(r.get("updated", ""))
        seen = None
        try:  # first_seen only counts when a previous version was on record (not the bootstrap read)
            seen = dt.datetime.fromisoformat(r.get("first_seen_live_et") or "") if r.get("previous") else None
        except ValueError:
            seen = None
        # listing dates are day-granular: count a day once, in the window that ends on it
        in_win = bool(upd and win.start.date() < upd <= win.end.date()) or bool(seen and win.has(seen))
        if not in_win:
            continue
        items.append({
            "label": "product released", "section": "products", "lane": "Products",
            "what": f"{product} {r['version']} live on the {r.get('store', 'store')}",
            "before": (f"store {r['previous']}" if r.get("previous") else "previous store version"),
            "now": f"public listing shows {r['version']} (updated {r.get('updated') or 'n/a'}; {users_text(r)})",
            "why": "a current build in users' hands", "live_url": r["url"], "available_at": r["url"],
            "expect_store_version": r["version"], "happened": True,
            "evidence": f"{r['url']} read {r.get('checked_et', '')}",
            "remaining": "adoption: installs and first real use",
            "short": f"{product} {r['version']} is live on the {r.get('store', 'store')} ({users_text(r)}). Evidence: public listing read {r.get('checked_et', '')}",
        })
    return items


def _ver_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", _s(v))[:4])


def _latest_ticket(glob_pat: str, home: Path | None = None):
    home = Path(home) if home is not None else Path.home()
    try:
        c = [p for p in home.glob(glob_pat) if p.is_dir() and (p / "RESULT.md").is_file()]
    except OSError:
        return None
    return max(c, key=lambda p: (p / "RESULT.md").stat().st_mtime) if c else None


SAFE6_WAIT_ID = "mini-ticket:safe-188-asc-signin"
_SAFE6_BLOCKED_RE = re.compile(r"Safe 6\.0 submit waits only on Rodney's App Store Connect sign-in.*?records every answer\.")


def status_is_stale(reported_at, newest_evidence_at) -> bool:
    """A status is stale when newer evidence exists than the evidence the status was built from.
    Dec 4 2026: the daily report kept saying Safe 6.0 was blocked on sign-in (a Nov 29 RESULT.md) after
    build 188 entered review (Dec 4 about 6:15 AM ET, recorded in state/waiting_on_rodney.json)."""
    if reported_at is None:
        return newest_evidence_at is not None
    if newest_evidence_at is None:
        return False
    return reported_at < newest_evidence_at


def _find_wait_item(obj, ident):
    if isinstance(obj, dict):
        if obj.get("id") == ident or ident in obj:
            hit = obj.get(ident) if ident in obj and isinstance(obj.get(ident), dict) else obj
            if isinstance(hit, dict) and ("note" in hit or "status" in hit):
                return hit
        for v in obj.values():
            r = _find_wait_item(v, ident)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_wait_item(v, ident)
            if r:
                return r
    return None


def _asc_dt(text):
    """Parse an App Store Connect mail date like 'Fri, Dec 4, 2026, 9:29 PM' (narrow no-break space ok) as ET."""
    t = _s(text).replace("\u202f", " ").replace("\u00a0", " ")
    for fmt in ("%a, %b %d, %Y, %I:%M %p", "%a, %b %d, %Y, %I:%M%p"):
        try:
            return dt.datetime.strptime(t.strip(), fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def asc_safe_status(queue: Path | None = None) -> dict | None:
    """Newest App Store Connect status for Safe 6.0 as read from Gmail by tools/release_status_check.py
    (state/release_status.json, refreshed about every 30 min). When the latest read is empty (Gmail read
    flaked), fall back to the newest non-empty snapshot in state/release_status_changes.jsonl, never to a
    hand-written note. Dec 5 2026: the card said Waiting for Review after ASC had moved on."""
    q = Path(queue or Q)
    try:
        safe = (json.loads((q / "state" / "release_status.json").read_text(encoding="utf-8")).get("safe") or {})
    except (OSError, ValueError):
        safe = {}
    if _s(safe.get("review_status")):
        at = _asc_dt(safe.get("review_status_at"))
        return {"status": _s(safe["review_status"]), "at": at,
                "evidence": "App Store Connect email " + (f"{at:%b %-d %-I:%M %p} ET" if at else _s(safe.get("review_status_at")))}
    try:
        rows = [json.loads(x) for x in (q / "state" / "release_status_changes.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        rows = []
    for r in reversed(rows):
        st = _s((r.get("snapshot") or {}).get("safe_review_status"))
        if st:
            return {"status": st, "at": None, "evidence": f"App Store Connect email (last read {_s(r.get('at'))})"}
    return None


def safe6_work_state(queue: Path | None = None) -> dict | None:
    """Live fix-and-resubmit work for Safe 6.0 from state/safe6/RESULT.md (written by the crash-fix lane).
    Dec 5 2026: the report told Rodney someone still needed to read Apple's build 188 notes after the
    rejection had been read and build 189 dispatched (9:26 AM), because only ASC mail was consulted."""
    f = Path(queue or Q) / "state" / "safe6" / "RESULT.md"
    try:
        txt = f.read_text(encoding="utf-8")
        at = dt.datetime.fromtimestamp(f.stat().st_mtime, ET)
    except OSError:
        return None
    m = re.search(r"^STATUS:\s*(\S+)", txt, re.M)
    b = re.search(r"Build number:\s*(\d+)", txt) or re.search(r"build (\d{3})", txt)
    need = re.search(r"^NEED:\s*(.+)$", txt, re.M)
    return {"status": m.group(1) if m else "UNKNOWN", "build": b.group(1) if b else "", "at": at,
            "need": _s(need.group(1)) if need else "", "evidence": f"state/safe6/RESULT.md {at:%b %-d %-I:%M %p} ET"}


def safe6_texts(status: str, evidence: str, work: dict | None = None) -> tuple[str, str]:
    """(advanced, next) lines for the Safe 6.0 product line from the newest ASC status, overlaid with the
    live fix lane (state/safe6/RESULT.md) when a rejection has already been read and acted on."""
    s = _s(status).lower()
    if work and s in ("unresolved issues", "rejected", "metadata rejected", "developer rejected", "invalid binary"):
        b, ws = work.get("build") or "next", _s(work.get("status")).upper()
        adv = (f"build 188 rejected ({evidence}), notes already read; build {b} fix lane: {ws} ({work['evidence']})")
        if ws.startswith("SUBMITTED") or ws == "FIXED_UPLOADED_SUBMITTED":
            nxt = f"build {b} submitted for review; track it in App Store Connect"
        elif ws == "FIXED_UPLOADED":
            nxt = f"build {b} uploaded; attach it to version 6.0 and Add for Review"
        else:
            nxt = f"build {b} is fixed and archived; finish upload and submit" + (f" (needs: {work['need']})" if work.get("need") else "")
        return adv, nxt
    if s == "waiting for review":
        return ("build 188 submitted for review, Waiting for Review", SAFE6_IN_REVIEW_NEXT)
    if s == "in review":
        return (f"build 188 In Review at Apple ({evidence})",
                "build 188 is In Review at Apple (" + evidence + "); no Rodney sign-in is needed and it must not be re-submitted")
    if s in ("unresolved issues", "rejected", "metadata rejected", "developer rejected", "invalid binary"):
        return (f"build 188 reached App Review; Apple flagged an issue with the submission ({evidence})",
                "build 188: Apple flagged an issue with the submission (" + evidence + "); read the App Review notes in App Store "
                "Connect, then fix or answer them; do not re-submit build 188 unchanged")
    return (f"build 188 status in App Store Connect: {status} ({evidence})",
            f"build 188 status in App Store Connect is {status} ({evidence}); track it and do not re-submit it")


def safe6_live_status(queue: Path | None = None, home: Path | None = None) -> dict:
    """Safe 6.0 status from the NEWEST evidence, never a cached note. Sources: the latest
    T-*safe-188-asc-submit* RESULT.md (mtime) and the Waiting-for-Review record in state/waiting_on_rodney.json
    (timestamp inside its note). Returns {state: in_review|blocked|unknown, evidence, at}."""
    q = Path(queue or Q)
    asc = asc_safe_status(q)
    if asc:
        return {"state": "asc", "status": asc["status"], "evidence": asc["evidence"], "at": asc["at"],
                "work": (lambda w: w if w and (asc["at"] is None or w["at"] >= asc["at"]) else None)(safe6_work_state(q))}
    ticket_state, ticket_at, ticket_ev = "unknown", None, ""
    t = _latest_ticket("T-*safe-188-asc-submit*", home)
    if t:
        try:
            ticket_at = dt.datetime.fromtimestamp((t / "RESULT.md").stat().st_mtime, ET)
        except OSError:
            ticket_at = None
        if _text_head(t / "RESULT.md").startswith("STATUS: BLOCKED"):
            ticket_state, ticket_ev = "blocked", f"{t.name}/RESULT.md"
    wait_state, wait_at, wait_ev = "unknown", None, ""
    try:
        item = _find_wait_item(json.loads((q / "state" / "waiting_on_rodney.json").read_text(encoding="utf-8")), SAFE6_WAIT_ID)
    except (OSError, ValueError):
        item = None
    if item:
        note = _s(item.get("note"))
        m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) ET", note)
        if m:
            wait_at = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=ET)
        if re.search(r"waiting for review|in review|submitted", note + " " + _s(item.get("agent_can_finish")), re.I) \
                and _s(item.get("status")).lower() in ("resolved", "done", "closed"):
            wait_state, wait_ev = "in_review", "state/waiting_on_rodney.json " + SAFE6_WAIT_ID
    if wait_state == "in_review" and (ticket_at is None or not status_is_stale(wait_at, ticket_at)):
        return {"state": "in_review", "evidence": wait_ev, "at": wait_at}
    if ticket_state == "blocked":
        return {"state": "blocked", "evidence": ticket_ev, "at": ticket_at}
    return {"state": "unknown", "evidence": "", "at": None}


SAFE6_IN_REVIEW_NEXT = ("build 188 was submitted for review in regular Chrome on Dec 4 about 6:15 AM ET and is Waiting for "
                        "Review; no Rodney sign-in is needed and it must not be re-submitted")


_SAFE6_WAITING_CONSTRAINT_RE = re.compile(
    r"Safe 6\.0 build 188 was submitted for review in regular Chrome on Dec 4 about 6:15 AM ET and is Waiting for Review"
    r"(?: \(state/waiting_on_rodney\.json[^)]*\))?(?:; no Rodney sign-in is needed and it must not be re-submitted)?")
_SAFE6_WAITING_METRIC_RE = re.compile(r"Safe 6\.0 build 188 submitted for review Dec 4 about 6:15 AM ET, Waiting for Review")


def refresh_safe6_status(data: dict, queue: Path | None = None, home: Path | None = None) -> dict:
    """Rewrite every Safe 6.0 status claim in a report payload from the newest evidence (ASC mail first)."""
    st = safe6_live_status(queue, home)
    if st["state"] not in ("in_review", "asc"):
        return data
    if st["state"] == "asc":
        adv, nxt = safe6_texts(st["status"], st["evidence"], st.get("work"))
        label = st["status"]
    else:
        adv, nxt = "build 188 submitted for review, Waiting for Review", SAFE6_IN_REVIEW_NEXT
        label = "Waiting for Review"
    for d in data.get("products_detail") or []:
        if _s(d.get("product")) == "Safe 6.0":
            d["next"] = nxt
            d["advanced"] = adv
    new_lines = []
    for ln in data.get("binding_constraint_lines") or []:
        ln = _s(ln)
        ln = _SAFE6_BLOCKED_RE.sub(lambda _m: "Safe 6.0 " + nxt + " (" + st["evidence"] + ").", ln)
        if st["state"] == "asc" and _s(st["status"]).lower() != "waiting for review":
            ln = ln.replace(SAFE6_IN_REVIEW_NEXT, nxt)
            # shared objectives (docs/shared-memory/objectives.json) still carry hand-written Waiting for Review text
            ln = _SAFE6_WAITING_CONSTRAINT_RE.sub(lambda _m: "Safe 6.0 " + nxt, ln)
            ln = _SAFE6_WAITING_METRIC_RE.sub(lambda _m: "Safe 6.0 " + adv, ln)
        new_lines.append(ln)
    if new_lines:
        data["binding_constraint_lines"] = new_lines
    if data.get("next"):
        data["next"] = [re.sub(r"finish Safe 6\.0 export compliance and Add for Review",
                               f"track Safe 6.0 build 188 through App Store review ({label})", _s(n))
                        for n in data["next"]]
        if st["state"] == "asc":
            data["next"] = [n.replace("track Safe 6.0 build 188 through App Store review (Waiting for Review)",
                                      f"track Safe 6.0 build 188 through App Store review ({label})") for n in data["next"]]
    return data


def live_products_detail(detail: list[dict], stores: dict, checker=None, home: Path | None = None) -> list[dict]:
    """Overwrite the weekly snapshot's per-product lines with live facts where a live source exists."""
    checker = checker or live_check
    out = []
    for d in detail or []:
        d = dict(d)
        name = _s(d.get("product"))
        r = (stores or {}).get(name)
        if r and r.get("ok"):
            site = "site and pilot signup; " if name == "Vouch" else "landing page; "
            d["in_users_hands"] = f"{site}{r.get('store', 'store')} {r['version']} ({users_text(r)}, updated {r.get('updated') or 'n/a'})"
            d["available"] = True
            if name == "Vouch":
                t = _latest_ticket("T-*-vouch-056-cws-upload-submit", home)
                hosted = ""
                try:
                    with urllib.request.urlopen(urllib.request.Request(
                            "https://vouch.exampleowner.com/downloads/vouch-extension.zip",
                            headers={"User-Agent": "Mozilla/5.0 results_report", "Range": "bytes=0-0"}), timeout=15) as _r:
                        hosted = "hosted zip reachable"
                except Exception:  # noqa: BLE001
                    hosted = ""
                head = _text_head(t / "RESULT.md") if t else ""
                if _ver_tuple(r["version"]) >= (0, 5, 6):
                    # the public listing is the truth: a live release supersedes a stale BLOCKED upload ticket
                    d["next"] = f"0.5.6 live on the Chrome Web Store (listing updated {r.get('updated') or 'n/a'}); the older upload ticket status no longer applies"
                else:
                    d["next"] = (f"store {r['version']} live; next store upload staged (Vouch 0.5.6 CWS ticket)" if not t
                                 else f"store {r['version']} live; 0.5.6 upload ticket: " + head)
                if hosted:
                    d["advanced"] = (_s(d.get("advanced")) + "; " if _s(d.get("advanced")) else "") + "0.5.6 hosted download live"
            else:
                d["next"] = f"store {r['version']} live; release each merged batch and re-verify the listing"
        if name == "Phantom":
            lc = checker("https://phantom.exampleowner.com")
            if lc and lc.get("ok"):
                d["in_users_hands"] = "site live at phantom.exampleowner.com (HTTPS OK)"
                d["available"] = True
                if re.search(r"DNS|TLS", _s(d.get("next")), re.I) or _s(d.get("next")) in ("", "none set"):
                    d["next"] = "TLS and DNS verified live; next is a user-facing release"
        if name == "Safe 6.0":
            st = safe6_live_status(None, home)
            if st["state"] == "asc":
                d["advanced"], d["next"] = safe6_texts(st["status"], st["evidence"], st.get("work"))
            elif st["state"] == "in_review":
                d["next"] = SAFE6_IN_REVIEW_NEXT
                d["advanced"] = "build 188 submitted for review, Waiting for Review"
            elif st["state"] == "blocked":
                d["next"] = ("Submit for Review is approved and fully specified; waits only on Rodney's App Store "
                             "Connect sign-in in the Mini agent-parallel profile (session expired)")
        out.append(d)
    return out


def _text_head(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip().splitlines()[0][:80]
    except (OSError, IndexError):
        return ""


def _jobs_sheet_receipt_line(queue: Path | None = None) -> str:
    q = Path(queue or Q)
    p = q / "funnels" / "inputs" / "jobs.csv"
    try:
        meta = json.loads((q / "funnels" / "inputs" / "jobs.meta.json").read_text(encoding="utf-8"))
        with p.open(encoding="utf-8", errors="replace", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except (OSError, ValueError):
        return ""
    n = sum(1 for r in rows if re.search(r"\b1a[0-9a-f]{14}\b", r.get("Confirmation") or ""))
    src = "export endpoint" if "CSV export" in _s(meta.get("source")) else "gviz (may hide text cells)"
    return (f"Jobs Sheet: {n} rows carry a Gmail receipt id (live read {_et_short(meta.get('as_of', '?'))}, {src}); "
            f"{meta.get('applications', '?')} application rows.")


def refresh_weekly_failures(failures: list[str], stores: dict, queue: Path | None = None,
                            wk: dict | None = None) -> list[str]:
    """Drop or rewrite weekly-audit failure lines that live sources now contradict."""
    q = Path(queue or Q)
    out = []
    wk_file = Path(_s((wk or {}).get("_file")) or "")
    try:
        wk_mtime = (q / "reports" / wk_file.name).stat().st_mtime if wk_file.name else 0
    except OSError:
        wk_mtime = 0
    stripe_live = sorted((q / "funnels" / "inputs").glob("stripe-offer-account-live-*.json"))
    for f in failures or []:
        low = f.lower()
        if "stripe conflict" in low or "stripe readability" in low:
            if stripe_live and stripe_live[-1].stat().st_mtime > wk_mtime:
                continue  # resolved: live offer-account read exists after the weekly audit
        if "jobs sheet shows about" in low:
            line = _jobs_sheet_receipt_line(q)
            if line:
                out.append(re.sub(r"^\(open from weekly audit [^)]*\)\s*", "", line))
                continue
        if "no new store release" in low:
            rel = [f"{p} {r['version']}" for p, r in (stores or {}).items() if r.get("ok")]
            if rel:
                f = re.sub(r"no new store release", "store versions now " + ", ".join(rel), f, flags=re.I)
        if re.search(r"phantom[^;]*(does not resolve|dns|tls)", low):
            lc = live_check("https://phantom.exampleowner.com")
            if lc.get("ok"):
                f = re.sub(r";?\s*phantom\.exampleowner\.com does not resolve \(DNS\)\.?",
                           "; phantom.exampleowner.com verified live over HTTPS", f)
        out.append(f)
    return out


def _paylink_verified(queue: Path | None = None) -> bool:
    snaps = sorted((Path(queue or Q) / "funnels" / "inputs").glob("stripe-offer-account-live-*.json"))
    try:
        t = snaps[-1].read_text(encoding="utf-8") if snaps else ""
    except OSError:
        return False
    return "buy.stripe.com/" in t and '"active": true' in t and '"livemode": true' in t


def refresh_next_items(items: list[str], stores: dict, queue: Path | None = None) -> list[str]:
    """Rewrite weekly 'next' steps that live sources show are already done."""
    out = []
    for n in items or []:
        for p, r in (stores or {}).items():
            if not r.get("ok"):
                continue
            m = re.search(rf"upload {p} (\d+(?:\.\d+)+) to the ([A-Z][\w ]*?Store)", n)
            if m and _vkey(r["version"]) >= _vkey(m.group(1)):
                n = n.replace(m.group(0), f"ship the next {p} build to the {m.group(2)}, where {r['version']} is the current public version,")
        if _paylink_verified(queue):
            n = re.sub(r",? and verify a live \$149 pay link so outreach can carry a tagged link",
                       "; the $149 pay link is verified live, so outreach can carry a tagged link", n)
        out.append(n)
    return out


def finished_breakdown_line(collected: dict) -> str:
    """Every finished outcome row in exactly one bucket; the buckets always sum to 'finished'."""
    vc = collected.get("verdicts") or {}
    total = int(collected.get("attempts", 0) or 0)
    if not vc:
        return ""
    parts = [(k, v) for k, v in sorted(vc.items(), key=lambda kv: -kv[1])]
    s = sum(v for _, v in parts)
    tag = "sums to finished" if s == total else f"MISMATCH: buckets {s} vs finished {total}"
    return (f"Finished breakdown ({tag} {total:,}): " + "; ".join(f"{k} {v:,}" for k, v in parts) + ".")


def blocked_groups_line(collected: dict, top: int = 3) -> str:
    b = collected.get("blocked") or []
    if not b:
        return ""
    c = Counter(re.sub(r"-\d{4}(-\d{4})?$", "", re.sub(r"^T-\d+-", "", r.get("name") or "")) for r in b)
    return (f"Blocked {len(b)}: " + "; ".join(f"{n} x {k[:60]}" for k, n in c.most_common(top)) + ".")


def daily_data(now: dt.datetime, hours: int = 24, collected: dict | None = None, live: bool = True) -> dict:
    """Build render() input for a daily report from existing ledgers only (no new tracking system):
    Stripe snapshot, Jobs-confirmed receipts, dispatch outcomes, and the latest weekly-results JSON."""
    import morning_report_doc as mrd
    now = _as_et(now)
    win = mrd.Window(now - dt.timedelta(hours=hours), now)
    if collected is None:
        names = {r[0]: r[1] for r in mrd.tsv(Q / "dispatch" / "launched.tsv") if len(r) >= 2}
        collected = mrd.collect(win, names)
    items = []
    m = mrd.money()
    paid = m.get("paid_sessions") or []
    total = sum(float(x.get("amount") or x.get("amount_total") or 0) for x in paid) / 100.0
    revenue_line = (f"Revenue collected: ${total:,.2f} from {len(paid)} paid Stripe sessions this month "
                    f"(live read {_et_short(m.get('as_of') or '')}). Proposals and drafts are not revenue.")
    if paid and total > 0:
        items.append({"label": "revenue collected", "section": "revenue", "lane": "Money and consulting",
                      "what": f"${total:,.2f} collected", "before": "see previous report", "now": f"{len(paid)} paid sessions",
                      "why": "cash toward the $1k/day own-product goal", "amount": total,
                      "payment_source": ", ".join(str(x.get("id", "")) for x in paid[:3]),
                      "evidence": "funnels/inputs/checkout-sessions.json " + ", ".join(str(x.get("id", "")) for x in paid[:3]),
                      "remaining": "repeatable channel"})
    rec = mrd.receipt_backed_applications(win)
    if rec:
        names_ = ", ".join(dict.fromkeys((x.get("company") or "?").strip() or "?" for x in rec))
        items.append({"label": "application submitted", "section": "employment", "lane": "Applications and jobs",
                      "what": f"{len(rec)} applications submitted with receipts ({names_})",
                      "before": "not applied", "now": "ATS or Gmail receipt on file", "happened": True,
                      "why": "pipeline toward a $170K+ role",
                      "receipt": ", ".join(x.get("message_id", "") for x in rec[:8]),
                      "evidence": "Gmail " + ", ".join(x.get("message_id", "") for x in rec[:5]),
                      "remaining": "recruiter replies and interviews"})
    wk = latest_weekly()
    for x in wk.get("items", []):
        d = _s(x.get("date"))
        try:
            when = _as_et(dt.datetime.fromisoformat(d)) if d else None
        except ValueError:
            when = None
        if when and win.start <= when < win.end:
            items.append(x)
    verified = collected.get("verified", [])
    by_goal = {}
    for r in verified:
        g = mrd.goal_of(r["name"])
        by_goal[g] = by_goal.get(g, 0) + 1
    ops = [f"Tickets finished {collected.get('attempts', 0):,}; verified {len(verified):,}; failed {len(collected.get('failed', [])):,}; "
           f"blocked {len(collected.get('blocked', [])):,}; deferred {collected.get('deferred', 0):,}; Codex launches {collected.get('codex_launches', 0):,}.",
           *([finished_breakdown_line(collected)] if finished_breakdown_line(collected) else []),
           *([blocked_groups_line(collected)] if blocked_groups_line(collected) else []),
           "Verified tickets by goal: " + (", ".join(f"{k} {v:,}" for k, v in sorted(by_goal.items(), key=lambda kv: -kv[1])) or "none") + ".",
           f"Opportunity ledger: {sum(collected.get('opps_new', {}).values()):,} new rows "
           f"({', '.join(f'{k} {v}' for k, v in collected.get('opps_new', {}).most_common(3)) or 'none'})."]
    # Mini Ops Nov 29: CoS results-first rewrite dropped these counts; keep them
    # in Operations. Values come from grok_budget.summarize and hours_today.
    try:
        import grok_budget as gb
        s = gb.summarize(Q, win.start, win.end)
        ops.append(
            f"Verify breakdown (grok_budget): finished {s.get('finished', 0):,}; "
            f"verify_fail {s.get('verify_fail', 0):,}; empty {s.get('empty', 0):,}; "
            f"deferred {s.get('deferred', 0):,}; in_flight {s.get('in_flight', 0):,}."
        )
    except Exception:  # ledger read must not break the report
        pass
    try:
        hrs = hours_today_snapshot(Q, now)
        if hrs:
            ops.append(
                f"Hours today: actual {hrs['actual']:.2f} h, projected {hrs['projected']:.2f} h."
            )
    except Exception:
        pass
    try:
        ops.append(grok_usage_line(Q, now))
    except Exception:
        ops.append(
            "Grok usage: no fresh usage snapshot on the Mini "
            "(daily budget ~15% of weekly, ~20% reserve)."
        )
    try:
        ops.extend(grok_pace_lines(Q, now))
    except Exception:
        pass
    ws = workstreams_from([r["name"] for r in verified])
    built = []
    if live:  # merged PRs in the window, grouped per repo with example capabilities; never counted as outcomes
        try:
            # GitHub's merged: filter is UTC. An ET evening merge can fall on the next UTC date.
            start_utc = _as_et(win.start).astimezone(dt.timezone.utc)
            end_utc = _as_et(win.end).astimezone(dt.timezone.utc)
            built = pr_rollup(merged_prs(f"{start_utc:%Y-%m-%d}", f"{end_utc:%Y-%m-%d}"))
        except Exception:
            built = []
    stores = {}
    if live:
        try:
            stores = live_store_versions(now)
            items.extend(store_release_items(stores, win))
        except Exception:  # live read must not break the report
            stores = {}
    try:
        extra = {}
        ab = (_jobs_board_entry(_load_scoreboard(Q)).get("apps_sent_receipted") or {}) if live else {}
        if ab.get("today") is not None and ab.get("week_to_date") is not None and not any(
                (x.get("label") == "application submitted") for x in items):
            extra["Jobs: applications"] = (f"{ab['today']} receipted applications today, {ab['week_to_date']} this week "
                                           f"(bets scoreboard)")
        ws = workstream_outcomes(ws, items, built, extra)
    except Exception:  # outcome mapping must not break the report
        pass
    raw_fail = [f"(open from weekly audit {wk.get('_file', '')}) {f}" for f in (wk.get("failures") or [])[:4]]
    failures = refresh_weekly_failures(raw_fail, stores, Q, wk) if live else raw_fail
    data = {"window": f"{win.start:%a %b %-d %I:%M %p} to {win.end:%a %b %-d %I:%M %p} ET",
            "goals": wk.get("goals") or ["~$1k/day own-product revenue", "a $170K+ job", "products in users' hands"],
            "items": items, "revenue_line": revenue_line, "activity": by_goal, "failures": failures,
            "next": refresh_next_items(wk.get("next") or [], stores) if live else (wk.get("next") or []),
            "operations": ops, "workstreams": ws, "built": built,
            "products_detail": (live_products_detail(wk.get("products_detail") or [], stores) if live
                                else (wk.get("products_detail") or [])), "queue": str(Q),
            "_checker": live_check if live else None}
    try:
        data["binding_constraint_lines"] = binding_constraint_lines(data)
    except Exception:
        pass
    if live:
        try:
            data["binding_constraint_lines"] = refresh_binding_metrics(
                data.get("binding_constraint_lines") or [], Q, m, stores)
        except Exception:  # live refresh must not break the report
            pass
        try:
            data["bets_lines"] = bets_scoreboard_lines(Q)
        except Exception:
            data["bets_lines"] = ["- Bets scoreboard: scoreboard not written yet (state/bets_scoreboard.json)."]
    try:
        data = refresh_daily_claims(data, checker=live_check if live else None, live=live, now=now)
    except Exception:
        pass
    if live:
        try:
            data = refresh_safe6_status(data)
        except Exception:  # live refresh must not break the report
            pass
    return data


def daily_lines(now: dt.datetime, hours: int = 24, collected: dict | None = None, live: bool = True,
                title: str = "RESULTS (read this first)") -> list[str]:
    data = daily_data(now, hours, collected, live)
    checker = data.pop("_checker", None)
    return render(data, title=title, word_cap=DAILY_WORD_CAP, checker=checker, layout="daily").rstrip("\n").split("\n")


FOLDER_NAME = "Results Reports"
FOLDER_STATE = Q / "state" / "results-reports-folder.json"
UPLOAD_LOG = Q / "state" / "results-reports-uploads.jsonl"
KNOWN_WEEKLY_DOC_ID = "1zE8UXdTcGk6_mb9TR0mctjS7clStLVf4Ye_oxqcK0eg"  # already-published week of Nov 23-29; move, do not copy
DRIVE_HELPER = Path(__file__).resolve().parent / "results_report_drive.mjs"
GDOC_CREATE = Path(__file__).resolve().parent / "gdoc_create.mjs"
DOCS_WRITER = Path(__file__).resolve().parent / "docs_code_writer.mjs"
NODE = "/opt/homebrew/bin/node"
RESULTS_FOLDER_ID = "1futBUXi6515WALwX2oxCAShGTIjqwV4y"


def _drive_event(detail: str) -> None:
    line = f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ET\tresults-report-drive\tresults-report-drive\t{str(detail).replace(chr(9), ' ').replace(chr(10), ' ')[:400]}\n"
    try:
        with (Q / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def load_folder_state(path: Path | None = None) -> dict:
    path = path or FOLDER_STATE
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_folder_state(data: dict, path: Path | None = None) -> None:
    path = path or FOLDER_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def append_upload_log(row: dict, path: Path | None = None) -> None:
    path = path or UPLOAD_LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=True) + "\n")


def lookup_upload(md: Path, path: Path | None = None, title: str | None = None) -> str | None:
    """Return a previously uploaded Doc id for this markdown path or exact title."""
    path = path or UPLOAD_LOG
    key = str(md)
    name = Path(key).name
    last_md = last_title = last_name = None
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("dry_run") or not row.get("id"):
                continue
            if not (row.get("ok") or row.get("created") or row.get("url")):
                continue
            if row.get("md") == key:
                last_md = row.get("id")
            if title and row.get("title") == title:
                last_title = row.get("id")
            row_name = Path(str(row.get("md") or "")).name
            if name.startswith("daily-results-") and row_name == name:
                last_name = row.get("id")
    except OSError:
        return None
    return last_md or last_title or last_name


def _node_json(script: Path, payload: dict, timeout: int = 240, runner=None) -> dict:
    run = runner or subprocess.run
    proc = run(
        [NODE if Path(NODE).is_file() else "node", str(script)],
        input=json.dumps(payload),
        capture_output=True, text=True, timeout=timeout, cwd=str(Q),
    )
    stdout = (proc.stdout or "").strip()
    raw = stdout.splitlines()[-1] if stdout else "{}"
    try:
        data = json.loads(raw)
    except ValueError:
        data = {"ok": False, "detail": (stdout or proc.stderr or "no json from helper")[:300]}
    if not isinstance(data, dict):
        data = {"ok": False, "detail": "helper returned a non-object"}
    if proc.returncode != 0 and data.get("ok") is not False:
        data["ok"] = False
        data["detail"] = data.get("detail") or f"helper exit {proc.returncode}"
    return data


def create_results_doc(title: str, text: str, runner=None) -> dict:
    """Create a Google Doc via the existing gdoc_create.mjs helper. Never used when a doc id already exists."""
    return _node_json(GDOC_CREATE, {"title": title, "text": text}, timeout=900, runner=runner)


def find_doc_by_title(title: str, folder_id: str = "", runner=None) -> str | None:
    """Return a Doc id in the Results Reports folder with this exact title, if any.

    Uses results_report_drive.mjs in find-only mode. Never creates, moves, trashes, or deletes.
    """
    if not title:
        return None
    st = load_folder_state()
    fid = folder_id or st.get("id") or RESULTS_FOLDER_ID
    try:
        data = _node_json(
            DRIVE_HELPER,
            {"folder_name": FOLDER_NAME, "folder_id": fid, "find_title": title, "move_ids": []},
            timeout=240, runner=runner,
        )
    except Exception:  # noqa: BLE001 - listing failure must not crash; caller may create
        return None
    found = data.get("found_id") if isinstance(data, dict) else None
    return str(found) if found else None


def update_results_doc(doc_id: str, text: str, runner=None) -> dict:
    """Replace the body of an existing Google Doc. Never creates a second Doc, never trash/delete."""
    data = _node_json(
        DOCS_WRITER,
        {"ops": [{"id": "body", "document_id": doc_id, "text": text, "replace": True}]},
        timeout=900, runner=runner,
    )
    rows = data.get("results") if isinstance(data, dict) else None
    row = rows[0] if isinstance(rows, list) and rows else (data if isinstance(data, dict) else {})
    if not isinstance(row, dict):
        row = {}
    ok = bool(row.get("ok"))
    detail = row.get("detail") or (data.get("error") if isinstance(data, dict) else "") or data.get("detail") or ""
    return {"ok": ok, "id": doc_id, "detail": str(detail)[:300]}


def _scrub_secret(msg: str) -> str:
    """Strip tokens and keys from a log or error line. Never print credentials."""
    s = str(msg)
    s = re.sub(r"(?i)(bearer\s+)\S+", r"\1[redacted]", s)
    s = re.sub(
        r'(?i)((?:api[_-]?key|access_token|refresh_token|authorization|token|secret|password)[\'"]?\s*[:=]\s*)\S+',
        r"\1[redacted]", s,
    )
    s = re.sub(r"(?i)(ya29\.|xox[a-zA-Z]-)[A-Za-z0-9._-]+", "[redacted]", s)
    return s[:400]


def job_error(stage: str, exc: BaseException, log_path: Path | None = None) -> str:
    """Append one ERROR line (ts, stage, exception) to the daily-job log and stderr."""
    ts = _as_et().strftime("%Y-%m-%d %H:%M:%S ET")
    line = f"ERROR ts={ts} stage={stage} {_scrub_secret(f'{type(exc).__name__}: {exc}')}"
    path = log_path or (Q / "state" / "results-report-daily.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    print(line, file=sys.stderr)
    return line


def place_in_results_folder(move_ids: list[str], folder_id: str = "", runner=None,
                            titles: dict | None = None, title: str | None = None) -> dict:
    """Find or create the Results Reports folder and move existing Docs into it."""
    st = load_folder_state()
    fid = folder_id or st.get("id") or ""
    payload = {"folder_name": FOLDER_NAME, "folder_id": fid, "move_ids": move_ids}
    if titles:
        payload["titles"] = titles
    if title:
        payload["title"] = title
    return _node_json(DRIVE_HELPER, payload, timeout=240, runner=runner)



def _record_upload(result: dict, *, title: str = "", now: dt.datetime | None = None) -> dict:
    """Log an upload attempt and persist a Drive Doc URL under reports/ when one exists."""
    now = _as_et(now)
    ts = now.strftime("%Y-%m-%d %H:%M:%S ET")
    append_upload_log({**result, "ts": ts, "title": title})
    if result.get("url") and result.get("md") and not result.get("dry_run"):
        try:
            persist_results_doc_url(
                Path(result["md"]), str(result["url"]),
                title=title, doc_id=str(result.get("id") or ""),
                folder_url=str(result.get("folder_url") or ""),
                ts=ts, ok=bool(result.get("ok")),
            )
        except OSError:
            pass
    return result


_TRANSIENT_RX = re.compile(r"timeout|timed out|net::|navigat|ECONN|ETIMEDOUT|target closed", re.I)
RETRY_TRIES = 3
RETRY_SLEEP_S = 45


def _retry_transient(fn, tries: int | None = None, delay: float | None = None) -> dict:
    """Run a Drive helper; retry when it fails on a browser timeout (Dec 2 8:20 PM create timeout)."""
    import time as _time
    tries = tries or RETRY_TRIES
    delay = RETRY_SLEEP_S if delay is None else delay
    res: dict = {}
    for i in range(tries):
        try:
            res = fn()
        except subprocess.TimeoutExpired as exc:
            res = {"ok": False, "detail": f"helper timed out: {exc}"[:300]}
        if res.get("ok"):
            return res
        if not _TRANSIENT_RX.search(str(res.get("detail") or "")):
            return res
        if i < tries - 1:
            _time.sleep(delay)
    return res


def upload_results_report(md: Path, *, title: str | None = None, doc_id: str | None = None,
                          runner=None, create_runner=None, now: dt.datetime | None = None,
                          dry_run: bool = False) -> dict:
    """Upload a results report to the Results Reports Drive folder, or move an existing Doc.

    The local markdown is never deleted or rewritten. A failed upload is logged and
    returned as ok=False. If a Doc for this path or exact title already exists (upload
    log or folder listing), its body is updated in place and the Doc is moved if needed.
    Never creates a second Doc for the same day, never trash/delete.
    dry_run=True returns without calling Drive helpers or writing the upload log.
    """
    now = _as_et(now)
    md = Path(md)
    result = {"ok": False, "id": "", "url": "", "folder_id": "", "folder_url": "",
              "md": str(md), "detail": "", "moved": False, "created": False, "updated": False}
    if dry_run:
        title = title or (md.stem.replace("-", " ") if md.stem else "")
        result["ok"] = True
        result["dry_run"] = True
        result["detail"] = "dry-run: not uploaded"
        result["id"] = doc_id or lookup_upload(md, title=title) or ""
        if result["id"]:
            result["url"] = f"https://docs.google.com/document/d/{result['id']}/edit"
        return result
    if not md.is_file():
        result["detail"] = f"missing markdown: {md}"
        _drive_event(result["detail"])
        return _record_upload(result, title=title or "", now=now)
    title = title or md.stem.replace("-", " ")
    known = doc_id or lookup_upload(md, title=title)
    if not known:
        known = find_doc_by_title(title, runner=runner)
    if not known and md.name.startswith("weekly-results-20261129"):
        known = KNOWN_WEEKLY_DOC_ID
    try:
        body = md.read_text(encoding="utf-8")
        if known:
            updated = _retry_transient(lambda: update_results_doc(known, body, runner=create_runner or runner))
            if not updated.get("ok"):
                result["id"] = known
                result["url"] = f"https://docs.google.com/document/d/{known}/edit"
                result["detail"] = f"doc update failed: {updated.get('detail') or 'no confirmation'}"
                _drive_event(f"FAIL md={md.name} {result['detail']}")
                return _record_upload(result, title=title, now=now)
            result["updated"] = True
        else:
            created = _retry_transient(lambda: create_results_doc(title, body, runner=create_runner or runner))
            known = created.get("id") or ""
            if not known:
                result["detail"] = f"doc create failed: {created.get('detail') or 'no id'}"
                _drive_event(f"FAIL md={md.name} {result['detail']}")
                return _record_upload(result, title=title, now=now)
            result["created"] = True
        placed = place_in_results_folder(
            [known], runner=runner,
            titles={known: title} if title else None,
            title=title,
        )
        if placed.get("folder_id"):
            save_folder_state({
                "name": FOLDER_NAME,
                "id": placed["folder_id"],
                "url": placed.get("folder_url") or f"https://drive.google.com/drive/folders/{placed['folder_id']}",
                "updated": now.strftime("%Y-%m-%d %H:%M:%S ET"),
                "created": bool(placed.get("folder_created")),
            })
            result["folder_id"] = placed["folder_id"]
            result["folder_url"] = placed.get("folder_url") or ""
        moved = {m.get("id"): m for m in (placed.get("moved") or [])}
        row = moved.get(known) or {}
        result["id"] = known
        result["url"] = row.get("url") or f"https://docs.google.com/document/d/{known}/edit"
        result["moved"] = bool(row.get("ok"))
        result["ok"] = bool(placed.get("ok") and row.get("ok"))
        result["detail"] = (placed.get("detail") or "") + (("; " + row.get("detail")) if row.get("detail") else "")
        if not result["ok"] and not result["detail"]:
            result["detail"] = "upload did not confirm the file is in the folder"
    except Exception as exc:  # noqa: BLE001 - markdown must stay on disk
        result["detail"] = f"{type(exc).__name__}: {exc}"[:300]
    flag = "ok" if result["ok"] else "FAIL"
    _drive_event(
        f"{flag} md={md.name} url={result.get('url') or 'none'} "
        f"folder={result.get('folder_url') or result.get('folder_id') or 'none'} {result.get('detail') or ''}"
    )
    return _record_upload(result, title=title, now=now)


def write_daily(now: dt.datetime, out: Path | None = None, collected: dict | None = None,
                live: bool = True) -> Path:
    """Write reports/daily-results-YYYYMMDD.md. Does not upload."""
    now = _as_et(now)
    out = out or (Q / "reports" / f"daily-results-{now:%Y%m%d}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    title = f"Daily results report, {now:%a %b %-d %Y}"
    lines = daily_lines(now, 24, collected=collected, live=live, title=title)
    url = known_results_doc_url(out, title=title)
    if url:
        lines = insert_drive_url_line(lines, url)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out




def run_daily(now: dt.datetime | None = None, out: Path | None = None, *,
              live: bool = True, upload: bool = True, dry_run: bool = False,
              log_path: Path | None = None) -> dict:
    """Collect, render, write, and optionally upload a daily results report.

    On any failure, writes one ERROR line (ts, stage, exception; no keys) and
    returns ok=False. dry_run writes a clearly named non-official file and
    does not touch Drive.
    """
    now = _as_et(now)
    title = f"Daily results report, {now:%a %b %-d %Y}"
    if dry_run and out is None:
        out = Q / "state" / f"daily-results-{now:%Y%m%d}-dry-run.md"
    elif out is None:
        out = Q / "reports" / f"daily-results-{now:%Y%m%d}.md"
    out = Path(out)
    stage = "collect"
    try:
        data = daily_data(now, 24, live=live)
        stage = "render"
        checker = data.pop("_checker", None)
        lines = render(data, title=title, word_cap=DAILY_WORD_CAP,
                       checker=checker, layout="daily").rstrip("\n").split("\n")
        known_url = known_results_doc_url(out, title=title)
        if known_url:
            lines = insert_drive_url_line(lines, known_url)
        stage = "write"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if dry_run:
            return {
                "ok": True, "md": str(out), "dry_run": True,
                "upload": {"ok": True, "dry_run": True, "detail": "dry-run: not uploaded",
                           "id": "", "url": ""},
            }
        if not upload:
            return {"ok": True, "md": str(out), "upload": None}
        stage = "upload"
        up = upload_results_report(out, title=title)
        url = (up.get("url") or known_url or "").strip()
        if url:
            persist_results_doc_url(
                out, url, title=title, doc_id=str(up.get("id") or ""),
                folder_url=str(up.get("folder_url") or ""),
                ts=_as_et(now).strftime("%Y-%m-%d %H:%M:%S ET"),
                ok=bool(up.get("ok")),
            )
            if ensure_drive_url_in_markdown(out, url) and up.get("id") and not up.get("dry_run"):
                try:
                    update_results_doc(up["id"], out.read_text(encoding="utf-8"))
                except Exception:
                    pass
        if not up.get("ok"):
            job_error("upload", RuntimeError(up.get("detail") or "upload failed"), log_path)
            return {"ok": False, "stage": "upload",
                    "detail": _scrub_secret(str(up.get("detail") or "upload failed")),
                    "md": str(out), "upload": up}
        return {"ok": True, "md": str(out), "upload": up}
    except Exception as exc:  # noqa: BLE001 - job must log and return
        job_error(stage, exc, log_path)
        return {"ok": False, "stage": stage, "detail": _scrub_secret(f"{type(exc).__name__}: {exc}"),
                "md": str(out), "upload": None}


def weekly(items_path: Path, out: Path | None) -> Path:
    data = json.loads(items_path.read_text())
    title = data.get("title") or f"Weekly results report, {data.get('window', '')}"
    text = render(data, title=title)
    out = out or items_path.with_suffix(".md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("weekly"); w.add_argument("--items", required=True); w.add_argument("--out")
    w.add_argument("--no-upload", action="store_true", help="write the local markdown only")
    d = sub.add_parser("daily", help="write reports/daily-results-YYYYMMDD.md and upload to Drive")
    d.add_argument("--out"); d.add_argument("--now"); d.add_argument("--no-upload", action="store_true")
    d.add_argument("--dry-run", action="store_true",
                   help="write a non-official local file and skip Drive")
    u = sub.add_parser("upload", help="upload or move an existing results markdown into the Drive folder")
    u.add_argument("--md", required=True); u.add_argument("--title"); u.add_argument("--doc-id")
    c = sub.add_parser("check"); c.add_argument("--items", required=True)
    k = sub.add_parser("cluster", help="per-workstream ticket counts and per-repo merged-PR rollup for a window")
    k.add_argument("--since", required=True); k.add_argument("--until", required=True); k.add_argument("--out")
    a = ap.parse_args(argv)
    if a.cmd == "cluster":
        import morning_report_doc as mrd
        tz = dt.datetime.now().astimezone().tzinfo
        s0 = dt.datetime.fromisoformat(a.since).replace(tzinfo=tz); s1 = dt.datetime.fromisoformat(a.until).replace(tzinfo=tz)
        names = {r[0]: r[1] for r in mrd.tsv(Q / "dispatch" / "launched.tsv") if len(r) >= 2}
        col = mrd.collect(mrd.Window(s0, s1), names)
        res = {"workstreams": workstreams_from([r["name"] for r in col.get("verified", [])]),
               "built": pr_rollup(merged_prs(a.since[:10], (s1 - dt.timedelta(seconds=1)).strftime("%Y-%m-%d")))}
        txt = json.dumps(res, indent=1)
        if a.out:
            Path(a.out).write_text(txt)
        print(txt)
        return 0
    if a.cmd == "weekly":
        p = weekly(Path(a.items), Path(a.out) if a.out else None)
        print(f"wrote {p} words={len(p.read_text().split())}")
        if not a.no_upload:
            up = upload_results_report(p)
            print(json.dumps({"upload_ok": up.get("ok"), "url": up.get("url"), "folder_url": up.get("folder_url"),
                              "detail": up.get("detail")}))
        return 0
    if a.cmd == "daily":
        when = _as_et(dt.datetime.strptime(a.now, "%Y-%m-%d %H:%M") if a.now else None)
        res = run_daily(when, Path(a.out) if a.out else None,
                        upload=not a.no_upload, dry_run=a.dry_run)
        p = Path(res["md"]) if res.get("md") else None
        if p is not None and p.is_file():
            print(f"wrote {p} words={len(p.read_text().split())}")
        up = res.get("upload")
        if up is not None:
            print(json.dumps({"upload_ok": up.get("ok"), "url": up.get("url"),
                              "folder_url": up.get("folder_url"), "detail": up.get("detail"),
                              "dry_run": bool(up.get("dry_run") or res.get("dry_run")),
                              "id": up.get("id"), "md": res.get("md")}))
        elif not res.get("ok"):
            print(json.dumps({"upload_ok": False, "detail": res.get("detail"), "stage": res.get("stage"),
                              "md": res.get("md")}))
        return 0 if res.get("ok") else 1
    if a.cmd == "upload":
        up = upload_results_report(Path(a.md), title=a.title, doc_id=a.doc_id)
        print(json.dumps({"upload_ok": up.get("ok"), "url": up.get("url"), "folder_url": up.get("folder_url"),
                          "id": up.get("id"), "detail": up.get("detail"), "md": up.get("md")}))
        return 0 if up.get("ok") else 1
    data = json.loads(Path(a.items).read_text())
    for x in data.get("items", []):
        it, notes = validate(x)
        print(f"{it['label']:22} {_clip(it['what'], 70)} {'; '.join(notes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
