#!/usr/bin/env python3
"""Learning bridge: one-way adapters from today's feeds into the canonical lesson store (t2210u area 2, Dec 4 2026).

Problem: Dec 4 added four places that record what worked and what failed (delegation_log.tsv, hitmiss.jsonl,
self_recovery/lessons.jsonl, learning_log.tsv via incident_log.py). Routing reads only state/postmortems.jsonl
(postmortem.retrieve -> dispatch preaction, route_lane, capability_routes, needs_rodney_guard, attempts). Result,
verified 19:50 ET: 0 of 199 live lessons mentioned Arclab, Squire, Slack, modal, browser host or 313, so none of
today's lessons could change a routing decision.

Decision: postmortems.jsonl stays the ONE lesson store. The other files keep their own job (delegation record,
behavior calibration feed, self-recovery event feed, incident narrative) and this bridge promotes their outcomes
into lessons. Nothing new is stored except a cursor (state/learning_bridge_cursor.json: which rows were bridged).

  learning_bridge.py sync [--dry-run]     idempotent; run by tools/self_recovery.py at the end of each pass
  learning_bridge.py seed [--dry-run]     one-time curated lessons from Dec 4 incidents (idempotent by seed key)
  learning_bridge.py status

Feeds -> lesson rows (postmortem.record_recovery_loop, merged by loop_key so counts accumulate, no spam):
  delegation_log.tsv  finished rows (latest revision): route "<bot> via <family>", situation "<task_type> <task>"
  hitmiss.jsonl       every hit or miss: route "rule: <rule>", hit=succeeded, miss=failed
  self_recovery/lessons.jsonl  resolved / exhausted events: route "selfrec <cls> <rung>"
  learning_log.tsv    rows with verify_status passed and keywords: postmortem.add lesson (working_path = new_fix)
Never deletes, never sends, never spends. Secrets never pass through (sources already refuse them).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def qroot(q=None) -> Path:
    return Path(q or os.environ.get("AGENT_QUEUE") or os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")


def _cursor_path(q):
    return qroot(q) / "state" / "learning_bridge_cursor.json"


def _load_cursor(q) -> dict:
    try:
        return json.loads(_cursor_path(q).read_text())
    except (OSError, ValueError):
        return {}


def _save_cursor(q, cur):
    p = _cursor_path(q)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=1, sort_keys=True))
    tmp.replace(p)


# --- curated seeds (each cites its evidence; written once, keyed by seed id) -----------------------------------
SEEDS = [
    dict(seed="dec4-google-signin-applescript", component="browser-signin", status="resolved",
         symptom="Google OAuth or LastPass sign-in needed on authorized web work",
         generalized_rule="For Continue with Google or LastPass sign-ins, go straight to Rodney's regular Chrome on the Mini, "
                          "driven by AppleScript (tab open plus execute javascript, no focus steal), instead of the isolated "
                          "agent profile, which has no Google session and no LastPass.",
         working_path="Codex screen lane drives Rodney's regular Chrome by AppleScript on the Mini (COS-277 Arclab, Dec 4 10:56 ET)",
         failed_approach="isolated agent profile: no LastPass, stopped at the password page (COS-290 attempt 1)",
         recovery_method="regular Chrome via AppleScript; LastPass in that Chrome; never print the password",
         applies_to=r"(?=.*\b(continue with google|sign in with google|google sign[- ]?in|google oauth|lastpass)\b).+",
         exceptions_rx=r"Person-54\.com", actions=["route", "retry", "blocker"], prefer_agent="Codex",
         route="applescript-regular-chrome", browser="regular-chrome", success_count=1, failure_count=0, last_outcome="succeeded",
         evidence=["~/COS-277-arclab-signup/RESULT.md STATUS: SUCCESS (signed in, dashboard.png)"]),
    dict(seed="dec4-isolated-profile-lastpass", component="browser-signin", status="open",
         symptom="isolated agent profile cannot complete LastPass password sign-ins",
         generalized_rule="Do not start a LastPass or Google sign-in in the isolated agent profile; it has no LastPass and it stops at the password page.",
         failed_approach="isolated agent profile on login.twilio.com: Password is required, LastPass unavailable (COS-290 attempt 1)",
         applies_to=r"(?=.*\b(continue with google|sign in with google|google sign[- ]?in|google oauth|lastpass)\b).+",
         actions=["route", "retry", "blocker"], route="isolated-agent-profile", success_count=0, failure_count=1, last_outcome="failed",
         evidence=["~/COS-290-twilio-313/RESULT.blocked-1.md"]),
    dict(seed="dec4-browser-host-applescript", component="browser-host", status="resolved",
         symptom="computer-use browser host reports unavailable or lists no browsers",
         generalized_rule="When the computer-use browser host is unavailable, do not wait on it or retry it: the regular Chrome on the "
                          "Mini is reachable by AppleScript (proven COS-277). Use that path, then continue the task.",
         working_path="Codex screen lane drives Rodney's regular Chrome by AppleScript on the Mini (COS-277 Arclab)",
         failed_approach="computer-use browser host for regular Chrome: unavailable, no browsers listed (COS-290 attempts 2 and 3)",
         recovery_method="AppleScript control of the already running regular Chrome; LastPass there",
         applies_to=r"(?=.*\b(browser host|computer[- ]use)\b)(?=.*\b(unavailable|no browsers?|blocked|failed)\b).+",
         actions=["route", "retry", "blocker"], prefer_agent="Codex", route="applescript-regular-chrome", browser="regular-chrome",
         success_count=1, failure_count=0, last_outcome="succeeded",
         evidence=["~/COS-277-arclab-signup/RESULT.md", "~/COS-290-twilio-313/RESULT.blocked-2.md", "~/COS-290-twilio-313/RESULT.md"]),
    dict(seed="dec4-browser-host-failed", component="browser-host", status="open",
         symptom="computer-use browser host unavailable twice on COS-290",
         generalized_rule="The computer-use browser host failed twice under the same conditions; do not repeat it unchanged.",
         failed_approach="computer-use browser host (COS-290 attempts 2 and 3, Dec 4)",
         applies_to=r"(?=.*\b(browser host|computer[- ]use)\b)(?=.*\b(unavailable|no browsers?|blocked|failed)\b).+",
         actions=["route", "retry", "blocker"], route="computer-use-browser-host", success_count=0, failure_count=2, last_outcome="failed",
         evidence=["~/COS-290-twilio-313/RESULT.blocked-2.md", "~/COS-290-twilio-313/RESULT.md"]),
    dict(seed="dec4-slack-promo-modal", component="slack-admin", status="open",
         symptom="Slack Pro trial-ended promo modal covers the workspace in the isolated agent profile",
         generalized_rule="Slack channel admin (archive, rename) cannot be done by the Slack connector (read and post only). Do it in the "
                          "Slack desktop app or Rodney's regular Chrome, dismiss the promo with Not now or Escape, never accept a trial or "
                          "upgrade, then verify with the Slack connector (slack_search_channels shows archived and the new name).",
         failed_approach="Codex screen lane in the isolated agent profile: promo modal, controls unusable, RUN_FAILED (T-22323, D-0019)",
         recovery_method="Slack desktop app or regular Chrome; dismiss the promo modal (connector is for read-back only)",
         applies_to=r"(?=.*\bslack\b)(?=.*\b(archive|rename|channel|modal|promo|admin)\w*).+",
         actions=["route", "retry", "blocker"], route="isolated-agent-profile", success_count=0, failure_count=1, last_outcome="failed",
         evidence=["state/delegation_log.tsv D-0019 rev 2", "events.log 2026-12-04 19:22 verify MISSING/RUN_FAILED"]),
    dict(seed="dec4-instinct-squire-readback", component="booking-squire", status="open",
         symptom="Instinct Squire checkout has been unreliable",
         generalized_rule="Keep Instinct for Squire bookings (it knows the barber, shop, service and time preferences), but never record "
                          "success on Instinct's word: confirm by the Squire confirmation email or the booking read-back first. If checkout "
                          "fails or nothing confirms within 2 hours, send one checkout-only retry to Instinct, then have Codex drive Rodney's "
                          "regular Chrome by AppleScript on getsquire.com within the pre-approved usual price only.",
         working_path="Instinct books via iMessage handoff, Chief of Staff verifies by Squire confirmation email read-back; fallback "
                      "regular Chrome via AppleScript on getsquire.com (pre-approved usual price only)",
         failed_approach="Instinct end to end including Squire checkout with no read-back (checkout unreliable before, D-0001 note)",
         applies_to=r"(?=.*\bsquire\b).+", actions=["route", "retry", "blocker"], prefer_agent="Instinct",
         route="instinct-squire-booking", success_count=0, failure_count=0, last_outcome="",
         evidence=["state/delegation_log.tsv D-0001 learned: Squire checkout unreliable before", "D-0018 pending, no confirmation yet"]),
]


def seed(q=None, dry=False) -> list[str]:
    import postmortem as pm
    q = qroot(q)
    cur = _load_cursor(q)
    done = cur.setdefault("seeds", {})
    out = []
    for s in SEEDS:
        if s["seed"] in done:
            out.append(f"{s['seed']}: already {done[s['seed']]}")
            continue
        data = {k: v for k, v in s.items() if k != "seed"}
        data.update(tags=["learning-bridge", "dec4", s["seed"]], source=f"learning_bridge seed:{s['seed']}",
                    lesson=s["generalized_rule"], scope="Dec 4 2026 incidents (t2210u area 3)")
        if dry:
            out.append(f"{s['seed']}: would add")
            continue
        obj = pm.add(data, queue=q, link_similar=False)
        done[s["seed"]] = obj["id"]
        out.append(f"{s['seed']}: {obj['id']} status={obj['status']}")
    if not dry:
        _save_cursor(q, cur)
    return out


# --- feeds ---------------------------------------------------------------------------------------------------
def _feed_delegations(q, cur, dry):
    import delegation_log as dl
    import postmortem as pm
    from route_advisor import family_of
    seen = cur.setdefault("delegation", [])
    n = 0
    for r in dl.current(dl.read_rows(q)):
        out = (r.get("outcome") or "").lower()
        if out not in ("success", "partial", "failed"):
            continue
        key = f"{r.get('id')}:{r.get('rev')}:{out}"
        if key in seen:
            continue
        fam = family_of(f"{r.get('tool', '')} {r.get('bot', '')}")
        ev = f"{r.get('id')} rev {r.get('rev')}: {(r.get('failure_reason') or r.get('learned') or out)[:240]}"
        if not dry:
            pm.record_recovery_loop(route=f"{r.get('bot')} via {fam}", outcome="succeeded" if out == "success" else "failed",
                                    evidence=ev, situation=f"{r.get('task_type')} {r.get('task')}"[:240], component="delegation",
                                    tool=(r.get("tool") or "")[:80], agent=r.get("bot") or "", queue=q, refresh_digest=False)
            seen.append(key)
        n += 1
    return n


def _jsonl(p: Path):
    try:
        for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines()):
            try:
                yield i, json.loads(line)
            except ValueError:
                continue
    except OSError:
        return


def _feed_hitmiss(q, cur, dry):
    import postmortem as pm
    upto = int(cur.get("hitmiss_line", -1))
    n = 0
    last = upto
    for i, r in _jsonl(q / "state" / "hitmiss.jsonl"):
        if i <= upto:
            continue
        if not dry:
            pm.record_recovery_loop(route=f"rule: {str(r.get('rule'))[:80]}", outcome="succeeded" if r.get("kind") == "hit" else "failed",
                                    evidence=str(r.get("note"))[:300], situation=str(r.get("rule"))[:200], component="behavior-hitmiss",
                                    agent=str(r.get("agent") or ""), queue=q, refresh_digest=False)
        last, n = i, n + 1
    if not dry:
        cur["hitmiss_line"] = last
    return n


def _feed_selfrec(q, cur, dry):
    import postmortem as pm
    upto = int(cur.get("selfrec_line", -1))
    n = 0
    last = upto
    for i, r in _jsonl(q / "state" / "self_recovery" / "lessons.jsonl"):
        if i <= upto:
            continue
        last = i
        if r.get("event") not in ("resolved", "exhausted"):
            continue
        if not dry:
            pm.record_recovery_loop(route=f"selfrec {r.get('cls')} {r.get('rung') or 'ladder'}",
                                    outcome="succeeded" if r.get("event") == "resolved" else "failed",
                                    evidence=f"{r.get('id')} {r.get('event')} at {r.get('at')}", situation=f"self recovery {r.get('cls')} {r.get('id')}",
                                    component="self-recovery", queue=q, refresh_digest=False)
        n += 1
    if not dry:
        cur["selfrec_line"] = last
    return n


def _feed_learning_log(q, cur, dry):
    import postmortem as pm
    p = q / "state" / "learning_log.tsv"
    if not p.exists():
        return 0
    seen = cur.setdefault("learning_log", [])
    latest = {}
    with p.open(encoding="utf-8", errors="replace") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            latest[r.get("lid")] = r
    n = 0
    for lid, r in latest.items():
        if (r.get("verify_status") or "") != "passed":
            continue
        key = f"{lid}:{r.get('rev')}"
        if key in seen:
            continue
        kws = [w for w in re.split(r"[,;\s]+", (r.get("patterns") or "") + " " + (r.get("signature") or "")) if len(w) >= 4][:3]
        if len(kws) < 2:
            continue
        applies = "".join(f"(?=.*\\b{re.escape(w)}\\b)" for w in kws) + ".+"
        if not dry:
            pm.add(dict(component=f"incident {r.get('area') or ''}".strip(), symptom=r.get("title"), status="resolved",
                        root_cause=r.get("root_cause"), fix=r.get("new_fix"), working_path=r.get("new_fix"),
                        generalized_rule=f"{r.get('title')}: {r.get('new_fix')}"[:400], applies_to=applies,
                        actions=["route", "retry", "blocker"], evidence=[f"state/learning_log.tsv {lid} rev {r.get('rev')}"],
                        tags=["learning-bridge", "learning_log", lid], source=f"learning_bridge learning_log:{lid}"),
                   queue=q, link_similar=False)
            seen.append(key)
        n += 1
    return n


def sync(q=None, dry=False) -> dict:
    q = qroot(q)
    cur = _load_cursor(q)
    res = {}
    for name, fn in (("delegation", _feed_delegations), ("hitmiss", _feed_hitmiss), ("selfrec", _feed_selfrec),
                     ("learning_log", _feed_learning_log)):
        try:
            res[name] = fn(q, cur, dry)
        except Exception as e:  # noqa: BLE001 - one feed never blocks the others
            res[name] = f"error {type(e).__name__}: {e}"[:200]
    if not dry:
        _save_cursor(q, cur)
        if any(isinstance(v, int) and v for v in res.values()):
            try:
                import postmortem as pm
                pm.refresh_lessons_digest(q)
            except Exception:  # noqa: BLE001
                pass
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("sync", "seed"):
        s = sub.add_parser(c); s.add_argument("--dry-run", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "seed":
        print("\n".join(seed(a.queue, a.dry_run)))
    elif a.cmd == "sync":
        print(json.dumps(sync(a.queue, a.dry_run)))
    else:
        print(json.dumps(_load_cursor(a.queue), indent=1)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
