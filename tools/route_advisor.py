#!/usr/bin/env python3
"""Route advisor: pick the simplest authorized path with the strongest evidence (Rodney t2210u areas 2+3, Dec 4 2026).

ONE scoring function that every router calls, so history actually changes decisions:
  - dispatch_pass.py already writes the top postmortem lessons into TASK.md (postmortem.preaction) and swaps
    headless<->claude on proven evidence (postmortem.route_lane). Those stay the queue-level router.
  - tools/self_recovery.py asks ordered_rungs() for the fallback ladder order of a failed run (lessons first,
    failed routes last), so a recovery does not repeat a route that already failed under the same conditions.
  - tools/delegation_log.py add prints advise() for the task before the row is written (Chief of Staff and
    executor delegations to Instinct, Dots, Codex Cloud, Claude Code, Mini shell, connectors).

Evidence read (all READ ONLY; this module owns no record store):
  state/postmortems.jsonl      canonical lessons (postmortem.retrieve / failed_routes), incl. bridged feeds
  state/delegation_log.tsv     per bot x tool family x task_type outcomes, effort (minutes, revisions), recovery
  state/self_recovery/lessons.jsonl  rung applied / resolved / exhausted events
Effort, reliability and recovery per approach are derived, never typed in: scores --write renders the view
state/approach_scores.json (rebuildable, not a source of truth).

Authorization: money, signatures and sends stay where the rules put them (postmortem.HARD_HUMAN_RE, the send card,
ESCALATION_SEVERITY_RULE). The advisor never routes those away from Rodney unless the task says the spend is
pre-approved by a standing rule (example: rules/HAIRCUT_RULE.md usual price). Escalation is only for the 5 severe
conditions (self_recovery.severity mirrors rules/ESCALATION_SEVERITY_RULE.md).

CLI:
  route_advisor.py advise --task "..." [--task-type T] [--default "bot|tool"] [--json]
  route_advisor.py ladder --cls MODAL --text "..."          evidence-ordered self_recovery ladder
  route_advisor.py scores [--write]                         effort / reliability / recovery per approach
  route_advisor.py replay [--json] [--out FILE]             historical cases, before (static) vs after (history)
Never writes outside state/approach_scores.json (scores --write) and --out. Never sends, spends or deletes.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def queue_root(q=None) -> Path:
    return Path(q or os.environ.get("AGENT_QUEUE") or os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")


# --- approach families and simplicity (lower cost = simpler, fewer moving parts, fewer humans) ---------------
FAMILIES = [  # (family, regex over bot/tool/route/brief text, cost 1..5)
    ("connector-api", r"\b(connector|api\b|http post|sheets api|gh api|mcp)\b", 1),
    ("mini-shell", r"\b(mini shell|mac mini shell|shell|direct edit|xcodebuild|launchd|gh\b|git\b|python3? tools)\b", 1),
    ("chrome-applescript", r"applescript|execute javascript|regular chrome via applescript|chrome-applescript", 2),
    ("codex-cloud", r"codex cloud|cloud\.sh|cloud fill", 2),
    ("headless", r"\bheadless\b|codex exec|retry-codex", 2),
    ("claude-code", r"claude code|claude\.sh|\bclaude\b", 2),
    ("slack-desktop-app", r"slack (desktop )?app|slack\.app", 2),
    ("regular-chrome", r"regular (google )?chrome|everyday (google )?chrome|rodney'?s chrome|default profile", 3),
    ("computer-use-host", r"computer[- ]use|browser host", 4),
    ("isolated-browser", r"isolated (agent )?(browser|profile)|agent browser|agent-parallel|screen lane|playwright|cdp 9460", 3),
    ("human-agent-handoff", r"imessage handoff|\binstinct\b|\bdots\b|handoff", 3),
    ("chatgpt-handoff", r"chatgpt|codex desktop", 5),
    ("rodney", r"\brodney\b", 9),
]
FAMILY_COST = {f: c for f, _, c in FAMILIES}
RUNG_FAMILY = {  # self_recovery rung name -> family (same-lane rungs on the screen lane use the isolated profile)
    "everyday-chrome": "regular-chrome", "dismiss-in-everyday-chrome": "regular-chrome",
    "dismiss-and-retry": "isolated-browser", "computer-use-claude-code": "computer-use-host",
    "claude-code": "claude-code", "chatgpt-handoff": "chatgpt-handoff", "retry-codex": "headless",
    "retry-1": "same-lane", "retry-2": "same-lane", "retry-3": "same-lane",
}
# failed_routes() returns route/browser/agent strings from lessons; map them to families.
ROUTE_ALIASES = {"isolated-agent-profile": "isolated-browser", "computer-use-browser-host": "computer-use-host",
                 "applescript-regular-chrome": "chrome-applescript", "instinct-squire-checkout": "human-agent-handoff"}
PREAPPROVED_RX = re.compile(r"pre-?approved|usual price|standing approval", re.I)


def family_of(text: str) -> str:
    t = (text or "").lower()
    for fam, rx, _ in FAMILIES:
        if re.search(rx, t):
            return fam
    return "other"


def wilson_lb(ok: float, n: float, z: float = 1.64) -> float:
    if n <= 0:
        return 0.0
    p = ok / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return round(max(0.0, (c - r) / d), 3)


# --- evidence sources ----------------------------------------------------------------------------------------
def _pm():
    import postmortem
    return postmortem


def _parse(ts: str):
    for f in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime((ts or "")[:16] if "%M" in f else (ts or "")[:10], f)
        except ValueError:
            continue
    return None


def delegation_stats(q=None) -> dict:
    """Per approach key 'bot_family|task_type' and 'bot_family|*': finished counts, Wilson LB, median effort
    minutes (first to final revision), mean revisions, recovered (failed rev later followed by success)."""
    q = queue_root(q)
    try:
        import delegation_log as dl
        rows = dl.read_rows(q)
    except Exception:  # noqa: BLE001
        return {}
    by_id: dict = {}
    for r in rows:
        by_id.setdefault(r.get("id"), []).append(r)
    agg: dict = {}
    for did, revs in by_id.items():
        try:
            revs = sorted(revs, key=lambda r: int(r.get("rev") or 0))
        except ValueError:
            pass
        last = revs[-1]
        out = (last.get("outcome") or "").lower()
        bot = (last.get("bot") or "").strip()
        fam = family_of(f"{bot} {last.get('tool', '')}")
        outcomes = [(r.get("outcome") or "").lower() for r in revs]
        recovered = out == "success" and any(o in ("failed", "partial") for o in outcomes[:-1])
        t0, t1 = _parse(revs[0].get("recorded_at") or revs[0].get("date_et")), _parse(last.get("recorded_at") or "")
        minutes = (t1 - t0).total_seconds() / 60 if (t0 and t1 and out in ("success", "partial", "failed")) else None
        for key in (f"{bot.lower()}~{fam}|{(last.get('task_type') or '').lower()}", f"{bot.lower()}~{fam}|*"):
            a = agg.setdefault(key, dict(ok=0, partial=0, failed=0, pending=0, recovered=0, minutes=[], revisions=[], ids=[]))
            if out == "success":
                a["ok"] += 1
            elif out in ("partial", "failed"):
                a[out] += 1
            elif out == "pending":
                a["pending"] += 1
            a["recovered"] += int(recovered)
            a["revisions"].append(len(revs))
            if minutes is not None:
                a["minutes"].append(round(minutes))
            a["ids"].append(did)
    for a in agg.values():
        n = a["ok"] + a["partial"] + a["failed"]
        a["finished"] = n
        a["reliability_lb"] = wilson_lb(a["ok"], n)
        a["rate"] = round((a["ok"] + 1) / (n + 2), 3)
        m = sorted(a.pop("minutes"))
        a["effort_median_min"] = m[len(m) // 2] if m else None
        rv = a.pop("revisions")
        a["mean_revisions"] = round(sum(rv) / len(rv), 2) if rv else None
        fails = a["partial"] + a["failed"] + a["recovered"]
        a["recovery_rate"] = round(a["recovered"] / fails, 3) if fails else None
        a["ids"] = a["ids"][-8:]
    return agg


def rung_stats(q=None) -> dict:
    p = queue_root(q) / "state" / "self_recovery" / "lessons.jsonl"
    out: dict = {}
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        k = f"{r.get('cls')}|{r.get('rung') or '*'}"
        a = out.setdefault(k, dict(applied=0, resolved=0, exhausted=0))
        ev = r.get("event")
        if ev in a:
            a[ev] += 1
    return out


def lessons_for(text: str, q=None, limit: int = 5) -> list[dict]:
    pm = _pm()
    seen, hits = set(), []
    for act in ("route", "retry", "blocker"):
        for h in pm.retrieve(text, action=act, queue=q, limit=limit):
            if h.get("id") not in seen:
                seen.add(h.get("id"))
                hits.append(h)
    hits.sort(key=lambda h: -float(h.get("score") or 0))
    return hits[:limit]


def failed_families(text: str, q=None) -> list[str]:
    out = []
    for r in _pm().failed_routes(text, queue=q):
        fam = ROUTE_ALIASES.get(r) or family_of(r)
        if fam != "other" and fam not in out:
            out.append(fam)
    return out


# --- advise --------------------------------------------------------------------------------------------------
def _score(rel: float, cost: int, recovery) -> float:
    simplicity = 1 - (min(cost, 5) - 1) / 4
    return round(0.6 * rel + 0.25 * simplicity + 0.15 * (recovery if recovery is not None else 0.5), 3)


def advise(task: str, task_type: str = "", default: str = "", q=None, use_history: bool = True) -> dict:
    """Ranked approaches for a task. default = 'bot|tool' that would be used with no history (the static
    choice). use_history=False returns exactly that static choice (the 'before' of a replay)."""
    q = queue_root(q)
    text = f"{task} {task_type}"
    cands: dict = {}

    def cand(bot, tool, src):
        fam = family_of(f"{tool} {bot}") if tool else family_of(bot)
        key = f"{bot.lower()}~{fam}"
        c = cands.setdefault(key, dict(bot=bot, tool=tool, family=fam, cost=FAMILY_COST.get(fam, 3), sources=[],
                                       ok=0, fail=0, lessons=[], recovery=None, effort_median_min=None))
        if src not in c["sources"]:
            c["sources"].append(src)
        return c

    if default:
        b, _, t = default.partition("|")
        cand(b.strip(), t.strip(), "default")
    if not use_history:
        ranked = list(cands.values())
        for c in ranked:
            c["reliability"], c["score"] = 0.5, _score(0.5, c["cost"], None)
        return dict(task=task, chosen=ranked[0] if ranked else None, ranked=ranked, avoid=[], lessons=[], fallbacks=[],
                    escalate=None, mode="static (no history)")
    stats = delegation_stats(q)
    tt = (task_type or "").lower()
    for key, a in stats.items():
        bf, _, kt = key.partition("|")
        if kt != tt or not tt or not a["finished"]:
            continue  # pending-only history is not evidence
        bot, _, fam = bf.partition("~")
        c = cands.setdefault(bf, dict(bot=bot, tool=fam, family=fam, cost=FAMILY_COST.get(fam, 3), sources=[], ok=0,
                                      fail=0, lessons=[], recovery=None, effort_median_min=None))
        c["sources"].append(f"delegation_log {kt} {a['ok']}/{a['finished']} ids {','.join(a['ids'][-3:])}")
        c["ok"] += a["ok"]
        c["fail"] += a["partial"] + a["failed"]
        c["recovery"] = a["recovery_rate"]
        c["effort_median_min"] = a["effort_median_min"]
    hits = lessons_for(text, q)
    avoid = failed_families(text, q)
    for h in hits:
        if not (h.get("working_path") or h.get("prefer_agent")):
            # failure-only lesson: it feeds avoid; its suggested recovery becomes an unproven candidate
            rm = re.sub(r"\([^)]*\)", "", str(h.get("recovery_method") or ""))  # parentheticals are notes, not routes
            for part in re.split(r"[;,]| or | then ", rm):
                fam = family_of(part)
                if fam not in ("other", "rodney"):
                    c = cand(part.strip()[:40] or fam, fam, f"suggested by lesson {h.get('id')} (unproven)")
                    c["family"], c["cost"] = fam, FAMILY_COST.get(fam, 3)
            continue
        route = str(h.get("route") or "")
        wp = str(h.get("working_path") or "")
        fam_txt = " ".join([ROUTE_ALIASES.get(route.lower(), route), wp])
        agent = str(h.get("prefer_agent") or "").strip() or route or "lesson"
        c = cand(agent, ROUTE_ALIASES.get(route.lower(), "") or fam_txt[:120], f"lesson {h.get('id')}")
        fam = ROUTE_ALIASES.get(route.lower()) or family_of(route.replace("-", " "))
        if fam == "other":
            fam = family_of(fam_txt)
        if fam != "other":  # the lesson's own route decides the family; working_path may also name its fallbacks
            c["family"] = fam
            c["cost"] = FAMILY_COST.get(fam, 3)
        c["lessons"].append(h.get("id"))
        sc, fc = int(h.get("success_count") or 0), int(h.get("failure_count") or 0)
        c["ok"] += sc if sc or not h.get("proven") else 0.5  # a proven path with no counts yet is weak evidence
        c["fail"] += fc if not h.get("proven") else 0
    for c in cands.values():
        n = c["ok"] + c["fail"]
        rel = (c["ok"] + 1) / (n + 2)
        if c["family"] in avoid and not (c["lessons"] and c["ok"] > c["fail"]):
            rel = min(rel, 0.2)
            c["sources"].append("failed before under these conditions (postmortem.failed_routes)")
        c["reliability"] = round(rel, 3)
        c["score"] = _score(rel, c["cost"], c["recovery"])
    ranked = sorted(cands.values(), key=lambda c: (-c["score"], c["cost"]))
    escalate = None
    try:
        import self_recovery as sr
        escalate = sr.severity(task)
    except Exception:  # noqa: BLE001
        pass
    pm = _pm()
    money = bool(pm.HARD_HUMAN_RE.search(task or ""))
    note = ""
    if money and not PREAPPROVED_RX.search(task or ""):
        note = "Money, signature or contract step: stays with Rodney (Pay tap or card) whatever the evidence says."
    elif money:
        note = "Spend is pre-approved by a standing rule; still require a read-back receipt before success."
    fallbacks = []
    if ranked:
        top = ranked[0]
        for h in hits:  # families named in the chosen path's own lessons (e.g. "fallback regular Chrome via AppleScript")
            if h.get("id") in top["lessons"]:
                for part in re.split(r"[;,]| then | fallback ", f"{h.get('working_path') or ''}; {h.get('recovery_method') or ''}"):
                    fam = family_of(part)
                    if fam not in ("other", top["family"], "rodney") and fam not in avoid and fam not in fallbacks:
                        fallbacks.append(fam)
        for c in ranked[1:]:
            if c["family"] not in avoid and c["family"] not in (top["family"], "other") and c["family"] not in fallbacks:
                fallbacks.append(c["family"])
    return dict(task=task, task_type=task_type, chosen=ranked[0] if ranked else None, ranked=ranked[:6], avoid=avoid,
                fallbacks=fallbacks[:3],
                lessons=[{k: h.get(k) for k in ("id", "working_path", "failed_approach", "reliability", "proven")} for h in hits],
                escalate=escalate, authorization=note, mode="history")


# --- self_recovery ladder ordering ---------------------------------------------------------------------------
def order_ladder(cls: str, text: str, rungs: list[dict], q=None, use_history: bool = True) -> list[dict]:
    """rungs: [{name, lane, brief}] in static order. Returns a new list: proven lesson rungs first (when the
    lesson's family is not already in the ladder), rungs whose family failed under these conditions last,
    rung order otherwise kept unless self_recovery rung outcomes show a clear winner (resolved >= 2)."""
    if not use_history:
        return [dict(r, why="static ladder") for r in rungs]
    avoid = failed_families(text, q)
    rs = rung_stats(q)
    have = {RUNG_FAMILY.get(r["name"], family_of(r.get("brief", ""))) for r in rungs}
    front = []
    for h in lessons_for(text, q, limit=3):
        if not h.get("proven") or not h.get("working_path"):
            continue
        fam = family_of(f"{ROUTE_ALIASES.get(str(h.get('route') or '').lower(), '')} {h.get('working_path')}")
        if fam in have or fam in avoid or fam in ("rodney", "other"):
            continue
        lane = str(h.get("prefer_lane") or "").lower()
        front.append(dict(name=f"lesson-{h['id']}"[:60], lane=lane if lane in ("claude", "headless") else None,
                          brief="Proven path from history, try it first. " + _pm().lesson_hint(h),
                          why=f"proven lesson {h['id']} (reliability {h.get('reliability')})", family=fam))
        have.add(fam)
    mid, back = [], []
    for i, r in enumerate(rungs):
        fam = RUNG_FAMILY.get(r["name"], family_of(r.get("brief", "")))
        st = rs.get(f"{cls}|{r['name']}") or {}
        item = dict(r, family=fam, why=f"static position {i + 1}", resolved=st.get("resolved", 0), applied=st.get("applied", 0))
        if fam in avoid:
            item["why"] = f"demoted: {fam} failed before under these conditions"
            back.append(item)
        else:
            mid.append(item)
    if any(m["resolved"] >= 2 for m in mid):
        mid.sort(key=lambda m: -(m["resolved"] + 1) / (m["applied"] + 2))
        for m in mid:
            m["why"] += f"; rung history {m['resolved']}/{m['applied']} resolved"
    return front + mid + back


def ordered_rungs(q, cls, finding, inc, ladder, rung_cls):
    """self_recovery hook. Computes the evidence order once per incident and class, freezes it in the
    incident record (so rung indices stay stable across passes), and returns Rung objects."""
    store = inc.setdefault("ladder_order", {})
    if cls not in store:
        d = Path(finding.get("dir") or ".")
        text = " ".join([str(finding.get("evidence") or ""), d.name.replace("-", " ")] +
                        [_read(d / n, 3000) for n in ("TASK.md", "RESULT.md")])
        plan = order_ladder(cls, text, [dict(name=r.name, lane=r.lane, brief=r.brief, backoff=r.backoff) for r in ladder], q)
        store[cls] = [dict(name=p["name"], lane=p.get("lane"), brief=p.get("brief", ""), backoff=p.get("backoff", 2),
                           why=p.get("why", "")) for p in plan]
    return [rung_cls(p["name"], p.get("backoff", 2), p.get("lane"), p.get("brief", "")) for p in store[cls]]


def _read(p: Path, n: int) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")[:n]
    except OSError:
        return ""


# --- scores view ---------------------------------------------------------------------------------------------
def scores(q=None) -> dict:
    q = queue_root(q)
    pm = _pm()
    try:
        approach = (pm._load_hook_state(q).get("learning") or {}).get("approach_stats") or {}
    except Exception:  # noqa: BLE001
        approach = {}
    lanes = {}
    for k, r in approach.items():
        ok, fail = int(r.get("ok", 0)), int(r.get("fail", 0))
        lanes[k] = dict(ok=ok, fail=fail, reliability_lb=wilson_lb(ok, ok + fail),
                        effort_median_min=r.get("median_minutes") or r.get("minutes"))
    return dict(generated_at=datetime.now().strftime("%Y-%m-%d %H:%M ET"),
                note="VIEW. Rebuild with tools/route_advisor.py scores --write. Sources: delegation_log.tsv, "
                     "postmortem-hook.json approach_stats (queue lanes, verify-gate fed), self_recovery/lessons.jsonl.",
                delegations=delegation_stats(q), queue_lanes=lanes, recovery_rungs=rung_stats(q))


# --- replay --------------------------------------------------------------------------------------------------
CASES = [
    dict(id="arclab-google-signin", kind="advise",
         task="Create an account on a new web app with Continue with Google sign-in with Rodney's Google account and get the dashboard ready",
         task_type="account/signup", default="Codex|screen lane isolated agent browser profile",
         history="COS-277 Arclab (Dec 4 10:56 ET): Codex drove Rodney's regular Chrome by AppleScript, Google consent, SUCCESS. "
                 "COS-290 attempt 1: isolated profile had no LastPass, BLOCKED at the Twilio password page."),
    dict(id="instinct-squire-checkout", kind="advise",
         task="Book Rodney haircut with Person-12 on Squire (The Social Club Grooming) and pay through Squire checkout, pre-approved usual price",
         task_type="booking/appointment", default="Instinct|Squire (getsquire.com) via iMessage handoff, end to end incl. checkout",
         history="D-0001: Instinct knows barber, shop and preferences; its Squire checkout has been unreliable before. "
                 "D-0018 pending with no confirmation."),
    dict(id="slack-pro-modal", kind="ladder", cls="MODAL",
         text="T-22323 slack cleanup: archive #new-channel and #social, rename channel. Codex opened Slack in the isolated "
              "browser profile; a Slack Pro trial ended promo modal covered the workspace. RUN_FAILED.",
         history="D-0019 failed 19:22 ET: modal in isolated profile, 0 channels changed; Slack connector cannot archive or rename."),
    dict(id="313-browser-host-stall", kind="ladder", cls="BROWSER_HOST",
         text="COS-290 Twilio 313 number setup: STATUS BLOCKED. The computer-use browser host reported unavailable and listed "
              "no browsers. Regular Chrome required for LastPass sign in.",
         history="COS-290 attempts 2 and 3 BLOCKED on the computer-use browser host, while COS-277 drove the same regular Chrome by AppleScript."),
]


def _static_ladder(cls):
    import self_recovery as sr
    return [dict(name=r.name, lane=r.lane, brief=r.brief, backoff=r.backoff) for r in sr.LADDERS.get(cls, [])]


def _brief(c):
    return None if not c else {k: c.get(k) for k in ("bot", "family", "reliability", "score", "sources", "lessons", "effort_median_min", "recovery")}


def replay(q=None) -> list[dict]:
    out = []
    for case in CASES:
        if case["kind"] == "advise":
            before = advise(case["task"], case["task_type"], case["default"], q, use_history=False)
            after = advise(case["task"], case["task_type"], case["default"], q, use_history=True)
            b, a = before["chosen"], after["chosen"]
            agent_changed = (b or {}).get("family") != (a or {}).get("family") or (b or {}).get("bot") != (a or {}).get("bot")
            plan_changed = bool(after["fallbacks"] or after["avoid"] or after["lessons"])
            changed = "agent/route changed" if agent_changed else ("same agent, plan changed" if plan_changed else False)
            out.append(dict(case=case["id"], history=case["history"], before=_brief(b), after=_brief(a),
                            before_fallbacks=before["fallbacks"], after_fallbacks=after["fallbacks"],
                            after_ranked=[_brief(c) for c in after["ranked"][:4]], avoid=after["avoid"],
                            lessons=after["lessons"], authorization=after.get("authorization"), escalate=after["escalate"],
                            changed=changed))
        else:
            st = _static_ladder(case["cls"])
            before = order_ladder(case["cls"], case["text"], st, q, use_history=False)
            after = order_ladder(case["cls"], case["text"], st, q, use_history=True)
            out.append(dict(case=case["id"], history=case["history"],
                            before=[r["name"] for r in before],
                            after=[f"{r['name']} ({r.get('why')})" for r in after],
                            first_rung_after=after[0]["name"] if after else None,
                            changed=[r["name"] for r in before] != [r["name"] for r in after]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("advise"); a.add_argument("--task", required=True); a.add_argument("--task-type", default="")
    a.add_argument("--default", default=""); a.add_argument("--json", action="store_true")
    l = sub.add_parser("ladder"); l.add_argument("--cls", required=True); l.add_argument("--text", required=True)
    s = sub.add_parser("scores"); s.add_argument("--write", action="store_true")
    r = sub.add_parser("replay"); r.add_argument("--json", action="store_true"); r.add_argument("--out")
    ns = ap.parse_args(argv)
    q = queue_root(ns.queue)
    if ns.cmd == "advise":
        res = advise(ns.task, ns.task_type, ns.default, q)
        if ns.json:
            print(json.dumps(res, indent=1, default=str))
        else:
            print(summary_line(res))
    elif ns.cmd == "ladder":
        try:
            st = _static_ladder(ns.cls)
        except Exception:  # noqa: BLE001
            st = []
        for i, r in enumerate(order_ladder(ns.cls, ns.text, st, q), 1):
            print(f"{i}. {r['name']} lane={r.get('lane')} why={r.get('why')}")
    elif ns.cmd == "scores":
        res = scores(q)
        if ns.write:
            p = q / "state" / "approach_scores.json"
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(res, indent=1, default=str) + "\n")
            tmp.replace(p)
            print(p)
        else:
            print(json.dumps(res, indent=1, default=str))
    elif ns.cmd == "replay":
        res = replay(q)
        txt = json.dumps(res, indent=1, default=str)
        if ns.out:
            Path(ns.out).write_text(txt + "\n")
        print(txt)
    return 0


def summary_line(res: dict) -> str:
    c = res.get("chosen") or {}
    alts = ", ".join(f"{x['bot']}/{x['family']} {x['score']}" for x in (res.get("ranked") or [])[1:3])
    parts = [f"route_advisor: best = {c.get('bot')} via {c.get('family')} (score {c.get('score')}, reliability "
             f"{c.get('reliability')}, evidence: {'; '.join(c.get('sources') or [])[:220]})"]
    if alts:
        parts.append(f"alternatives: {alts}")
    if res.get("fallbacks"):
        parts.append(f"fallback order: {' -> '.join(res['fallbacks'])}")
    if res.get("avoid"):
        parts.append(f"avoid (failed before here): {', '.join(res['avoid'])}")
    if res.get("authorization"):
        parts.append(res["authorization"])
    if res.get("escalate"):
        parts.append(f"severe condition: {res['escalate']} (escalation allowed)")
    return " | ".join(parts)


if __name__ == "__main__":
    raise SystemExit(main())
