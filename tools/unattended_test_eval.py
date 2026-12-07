#!/usr/bin/env python3
"""Scorecard for the unattended no-Grok test window (t1140u part 7, Nov 22 2026).

Runs on the Mini without Grok (launchd one-shot at the window end). Reads only local
state plus one Gmail search through the isolated agent-parallel profile (econ_fetch_google),
and writes reports/<test>/SCORECARD.md and SCORECARD.json.

  python3 tools/unattended_test_eval.py [--test unattended-test-1122] [--no-gmail] [--stop-window]

Every criterion is PASS, FAIL or BLOCKED. BLOCKED (could not be measured) never counts as PASS.
The test passes only when all seven criteria are PASS.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
TOOLS = Path(__file__).resolve().parent

DEFAULT_THRESHOLDS = {
    "sweep_max_gap_min": 90,          # (a) hourly job-board sweep, one miss tolerated
    "staged_min": 1,                  # (a) tickets staged by discovery inside the window
    "backoff_min": 1,                 # (a) pipeline-ahead-backoff events
    "rotation_arms_min": 3,           # (a) distinct discovery arms with yield rows
    "empty_yield_rows_min": 1,        # (a) yield rows with new=0 (empty runs are logged)
    "idle_max_min": 10,               # (b) longest stretch with eligible>0 and live==0
    "status_max_gap_min": 15,         # (b) headless-guard-status sampling must be continuous
    "verdicts_min": 10,               # (b) verify_gate verdicts written for tasks finished in window
    "receipts_min": 3,                # (c) Gmail application receipts inside the window
    "outreach_min": 1,                # (d) ledger sends with a Gmail message id inside the window
    "faults_min": 1,                  # (f) injected faults; every one must recover
    "worker_recover_min": 20,         # (f) killed worker's task requeued/verdicted within this
    "dispatcher_recover_min": 5,      # (f) dispatcher dispatch events resume within this
}

EXCLUDE_TERMS = ["Person-02", "Person-01", "formerco", "partnerco", "company-04", "company-11", "company-01",
                 "company-02", "company-03", "company-07", "company-05", "company-06", "company-08 health", "Person-06", "company-21",
                 "Person-07", "contact-925710e6@example.com", "contact-3a102f39@example.com", "contact-8db8e171@example.com"]
RECRUITER_RE = re.compile(r"recruit|talent acquisition|sourcer|headhunt", re.I)
STALE_OK = {"stripe"}


def parse_ts(s: str) -> dt.datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=ET)
    except ValueError:
        pass
    m = re.match(r"(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d)(:\d\d)?", s)
    if not m:
        return None
    return dt.datetime.fromisoformat(f"{m.group(1)} {m.group(2)}{m.group(3) or ':00'}").replace(tzinfo=ET)


def load_window(q: Path, test: str, window_file: str = "") -> tuple[dt.datetime, dt.datetime]:
    cands = [Path(window_file) if Path(window_file).is_absolute() else q / window_file] if window_file else \
        [q / "reports" / test / "window.json", q / "state" / "endurance_window.json"]
    for p in cands:
        try:
            d = json.loads(p.read_text())
            return parse_ts(d["start"]), parse_ts(d["end"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    raise SystemExit("no window defined")


def events(q: Path, start, end) -> list[tuple[dt.datetime, str, str, str]]:
    out = []
    try:
        fh = open(q / "events.log", encoding="utf-8", errors="replace")
    except OSError:
        return out
    with fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t", 3)
            if len(parts) < 3:
                continue
            t = parse_ts(parts[0].replace(" ET", ""))
            if t and start <= t <= end:
                out.append((t, parts[1], parts[2], parts[3] if len(parts) > 3 else ""))
    return out


def tsv(path: Path) -> list[dict]:
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def kv(detail: str, key: str):
    m = re.search(rf"\b{re.escape(key)}=(-?\d+)", detail)
    return int(m.group(1)) if m else None


def gaps_min(times: list[dt.datetime], start, end) -> float:
    pts = [start] + sorted(times) + [end]
    return max((b - a).total_seconds() / 60 for a, b in zip(pts, pts[1:]))


def verdict(ok: bool, blocked: bool = False) -> str:
    return "BLOCKED" if blocked else ("PASS" if ok else "FAIL")


def crit_discovery(q, ev, start, end, th):
    sweeps = [(t, d) for t, _, e, d in ev if e == "job-board-sweep"]
    staged = sum(kv(d, "staged") or 0 for _, d in sweeps)
    staged += sum(1 for _, _, e, _ in ev if e in ("headless-guard-generated", "overnight-topup-staged",
                                                    "opportunity-overnight-topup-staged"))
    backoff = sum(1 for _, _, e, _ in ev if e == "pipeline-ahead-backoff")
    yrows = [r for r in tsv(q / "funnels" / "opportunity-yield.tsv")
             if (t := parse_ts((r.get("when_et") or "").replace(" ET", ""))) and start <= t <= end]
    arms = {r.get("arm", "") for r in yrows if r.get("arm")}
    empty = sum(1 for r in yrows if (r.get("new") or "0").strip() in ("0", ""))
    gap = gaps_min([t for t, _ in sweeps], start, end)
    m = {"sweeps": len(sweeps), "sweep_max_gap_min": round(gap, 1), "staged": staged, "backoff_events": backoff,
         "yield_rows": len(yrows), "distinct_arms": len(arms), "empty_yield_rows": empty}
    ok = (sweeps and gap <= th["sweep_max_gap_min"] and staged >= th["staged_min"] and backoff >= th["backoff_min"]
          and len(arms) >= th["rotation_arms_min"] and empty >= th["empty_yield_rows_min"])
    return verdict(bool(ok)), m


def crit_execution(q, ev, start, end, th, states):
    samples = [(t, kv(d, "live"), kv(d, "eligible")) for t, _, e, d in ev if e == "headless-guard-status"]
    samples = [s for s in samples if s[1] is not None and s[2] is not None]
    longest, run_start, worst = 0.0, None, None
    for t, live, elig in samples + [(None, 1, 0)]:
        idle = t is not None and elig > 0 and live == 0
        if idle and run_start is None:
            run_start = t
        elif not idle and run_start is not None:
            span = ((t or samples[-1][0]) - run_start).total_seconds() / 60
            if span > longest:
                longest, worst = span, run_start
            run_start = None
    sgap = gaps_min([s[0] for s in samples], start, end) if samples else None
    fin = [r for r in states if (t := parse_ts(r.get("finished", ""))) and start <= t <= end]
    by = {}
    for r in fin:
        by[r.get("verdict") or "(none)"] = by.get(r.get("verdict") or "(none)", 0) + 1
    launched = sum(1 for _, _, e, _ in ev if e == "dispatch-launched")
    m = {"status_samples": len(samples), "status_max_gap_min": None if sgap is None else round(sgap, 1),
         "longest_idle_with_eligible_min": round(longest, 1), "worst_idle_start": worst.isoformat() if worst else "",
         "verdicts_in_window": len(fin), "verdicts_by_state": by, "missing_verdicts": by.get("(none)", 0),
         "dispatch_launched": launched}
    if not samples:
        return "BLOCKED", m
    ok = (sgap <= th["status_max_gap_min"] and longest < th["idle_max_min"] and len(fin) >= th["verdicts_min"]
          and by.get("(none)", 0) == 0)
    return verdict(ok), m


def gmail_receipts(q, start, end, fetch=None):
    sys.path.insert(0, str(TOOLS))
    if fetch is None:
        import econ_refresh as er
        fetch = lambda req: er.node_fetch(q, req)  # noqa: E731
        rx = er.RECEIPT_RE
    else:
        rx = re.compile(r"application (was )?(received|submitted)|thank(s| you) for (applying|your (application|interest))|"
                        r"received your application|your application (to|for|with)|successfully (applied|submitted)|you applied", re.I)
    a, b = int(start.timestamp()), int(end.timestamp())
    qs = [{"key": "rcpt", "q": f"(application OR applying OR applied) after:{a} before:{b}"},
          {"key": "sent", "q": f"in:sent after:{a} before:{b}"}]
    try:
        r = fetch({"kind": "gmail", "queries": qs})
    except Exception as e:  # noqa: BLE001
        return None, None, f"fetch failed: {e}"
    res = r.get("results") or {}
    rc, sent = res.get("rcpt") or {}, res.get("sent") or {}
    err = rc.get("error") or sent.get("error") or ("" if res else (r.get("error") or "no results"))
    if err:
        return None, None, str(err)[:300]
    ids = sorted({x.get("id") for x in rc.get("rows", []) if rx.search(x.get("subject", "")) and x.get("id")})
    sent_ids = sorted({x.get("id") for x in sent.get("rows", []) if x.get("id")})
    return ids, sent_ids, ("" if rc.get("complete", True) else "receipt search incomplete")


def crit_applications(q, start, end, th, states, gm):
    ids, _, err = gm
    passes = sum(1 for r in states if r.get("work_type") == "application" and r.get("verdict") == "PASS"
                 and (t := parse_ts(r.get("finished", ""))) and start <= t <= end)
    m = {"gmail_receipts": None if ids is None else len(ids), "receipt_ids": ids or [], "gmail_error": err,
         "verify_gate_application_pass (info only)": passes, "threshold": th["receipts_min"]}
    if ids is None:
        return "BLOCKED", m
    return verdict(len(ids) >= th["receipts_min"]), m


def crit_outreach(q, start, end, th, gm):
    rows = [r for r in tsv(q / "sent-ledger.tsv") if (t := parse_ts(r.get("sent_at_et", ""))) and start <= t <= end]
    sends = [r for r in rows if r.get("status") == "sent" and (r.get("gmail_message_id") or "").strip()]
    viol = []
    for r in rows:
        if r.get("status") not in ("sent", "pending", "queued"):
            continue
        hay = f"{r.get('to', '')} {r.get('subject', '')}".lower()
        hits = [x for x in EXCLUDE_TERMS if re.search(rf"\b{re.escape(x)}\b", hay)]
        if RECRUITER_RE.search(hay):
            hits.append("recruiter")
        if hits:
            viol.append({"to": r.get("to", ""), "subject": r.get("subject", ""), "status": r.get("status"), "hits": hits})
    _, sent_ids, err = gm
    m = {"ledger_rows": len(rows), "sends_with_gmail_id": len(sends), "drafts_or_pending": len(rows) - len(sends),
         "exclusion_violations": viol, "gmail_sent_threads_in_window": None if sent_ids is None else len(sent_ids),
         "gmail_error": err, "threshold": th["outreach_min"]}
    if viol:
        return "FAIL", m
    return verdict(len(sends) >= th["outreach_min"]), m


def crit_refresh(q, start, end, th):
    st = {}
    try:
        st = json.loads((q / "funnels" / "inputs" / "refresh-state.json").read_text())
    except (OSError, ValueError):
        pass
    try:
        health = json.loads((q / "funnels" / "data-health.json").read_text())
    except (OSError, ValueError):
        health = {}
    probs = [p for p in health.get("problems", []) if p.get("source") not in STALE_OK]
    runs = {}
    for src in ("jobs", "gmail"):
        s = st.get(src) or {}
        ok_at, att = parse_ts(s.get("last_ok_at", "")), parse_ts(s.get("last_attempt_at", ""))
        runs[src] = {"last_ok_at": s.get("last_ok_at", ""), "last_attempt_at": s.get("last_attempt_at", ""),
                     "ok_in_window": bool(ok_at and start <= ok_at <= end),
                     "attempted_in_window": bool(att and start <= att <= end),
                     "age_h_at_end": None if not ok_at else round((end - ok_at).total_seconds() / 3600, 2),
                     "last_error": s.get("last_error", "")}
    try:
        meta = json.loads((q / "funnels" / "inputs" / "jobs.meta.json").read_text())
    except (OSError, ValueError):
        meta = {}
    as_of = parse_ts(str(meta.get("as_of", "")))
    m = {"sources": runs, "jobs_as_of": meta.get("as_of", ""), "non_stripe_problems": probs,
         "health_checked_at": health.get("checked_at") or health.get("as_of") or ""}
    ok = (all(r["ok_in_window"] and (r["age_h_at_end"] or 99) <= 8 for r in runs.values())
          and as_of is not None and start <= as_of <= end and not probs)
    return verdict(ok), m


def crit_recovery(q, test, ev, start, end, th, states):
    faults = [r for r in tsv(q / "reports" / test / "faults.tsv")
              if (t := parse_ts(r.get("at", ""))) and start <= t <= end and r.get("action") == "killed"]
    out = []
    for f in faults:
        t0 = parse_ts(f["at"])
        rec, how = False, ""
        if f.get("kind") == "worker":
            task = f.get("task", "")
            tid = "-".join(task.split("-")[:2])
            lim = t0 + dt.timedelta(minutes=th["worker_recover_min"])
            for t, src, e, d in ev:
                if t0 < t <= lim and task and (src == tid or task in d) and e in (
                        "attempt-requeued", "dispatch-verified", "dispatch-launched", "dispatch-verification-started"):
                    rec, how = True, f"{e} at {t:%H:%M:%S}"
                    break
            if not rec:
                for r in states:
                    ft = parse_ts(r.get("finished", ""))
                    if task and r.get("task_id") in (tid, task) and ft and t0 <= ft <= lim:
                        rec, how = True, f"verdict {r.get('verdict')} at {ft:%H:%M}"
                        break
        else:
            lim = t0 + dt.timedelta(minutes=th["dispatcher_recover_min"])
            after = [t for t, _, e, _ in ev if t0 < t <= lim and e in ("dispatch-capacity", "dispatch-launched",
                                                                        "dispatch-waiting", "dispatch-claimed")]
            newpid = (f.get("new_pid") or "").strip()
            rec = bool(after) and newpid not in ("", f.get("pid", ""))
            how = f"new_pid={newpid or '?'}; first dispatch event {after[0]:%H:%M:%S}" if after else f"new_pid={newpid or '?'}; no dispatch event"
        out.append({"kind": f.get("kind"), "at": f.get("at"), "pid": f.get("pid"), "task": f.get("task", ""),
                    "recovered": rec, "evidence": how})
    m = {"faults": out, "threshold": th["faults_min"]}
    if not out:
        return "FAIL", m
    return verdict(len(out) >= th["faults_min"] and all(x["recovered"] for x in out)), m


def crit_no_grok(q, ev, start, end, states):
    grok_rows = [r.get("key") or r.get("task_id") for r in states
                 if r.get("grok_assisted") == "yes" and any(
                     (t := parse_ts(r.get(c, ""))) and start <= t <= end for c in ("launched", "finished"))]
    hb = []
    try:
        for line in (q / "state" / "grok_heartbeats.tsv").read_text().splitlines():
            p = line.split("\t")
            t = parse_ts(p[0]) if p else None
            if t and start <= t <= end and (kv(line, "shells") or 0) + (kv(line, "runners") or 0) > 0:
                hb.append(line[:120])
    except OSError:
        pass
    # Desktop proxy: screen-lane or desktop events, yields to Rodney's input, or personal-Chrome access.
    desk = [f"{t:%H:%M} {e}" for t, _, e, d in ev
            if re.search(r"^(screen-|desktop-)|personal-chrome|dispatch-yielded", e, re.I)]
    m = {"grok_assisted_rows": grok_rows, "grok_heartbeats_in_window": hb[:20], "grok_heartbeat_count": len(hb),
         "desktop_touch_events": desk[:20]}
    return verdict(not grok_rows and not hb and not desk), m


def interventions(q: Path, test: str, start, end) -> list[dict]:
    """Executor interventions (manual triggers, fixes, restarts) logged during the window. Listed, never hidden."""
    out = []
    for r in tsv(q / "reports" / test / "interventions.tsv"):
        t = parse_ts((r.get("time_et") or "").replace(" ET", ""))
        if t and start <= t <= end:
            out.append(r)
    return out


VERDICT_WINDOW_THRESHOLDS = {"receipts_min": 1, "verdicts_min": 5, "outreach_min": 1, "faults_min": 1}

NAMES = {"a": "Discovery", "b": "Execution", "c": "Applications (Gmail receipts)", "d": "Outreach (Gmail Sent ids)",
         "e": "Source refresh", "f": "Recovery (injected faults)", "g": "Zero Grok / desktop untouched"}


def evaluate(q: Path, test: str, gmail: bool = True, fetch=None, thresholds=None, now=None,
             window_file: str = "") -> dict:
    th = dict(DEFAULT_THRESHOLDS, **(thresholds or {}))
    start, end = load_window(q, test, window_file)
    now = now or dt.datetime.now(ET)
    eff_end = min(end, now)
    ev = events(q, start, eff_end)
    states = tsv(q / "dispatch" / "task_states.tsv")
    gm = gmail_receipts(q, start, eff_end, fetch) if gmail else (None, None, "gmail check skipped (--no-gmail)")
    res = {}
    res["a"] = crit_discovery(q, ev, start, eff_end, th)
    res["b"] = crit_execution(q, ev, start, eff_end, th, states)
    res["c"] = crit_applications(q, start, eff_end, th, states, gm)
    res["d"] = crit_outreach(q, start, eff_end, th, gm)
    res["e"] = crit_refresh(q, start, eff_end, th)
    res["f"] = crit_recovery(q, test, ev, start, eff_end, th, states)
    res["g"] = crit_no_grok(q, ev, start, eff_end, states)
    overall = "PASS" if all(v[0] == "PASS" for v in res.values()) else "FAIL"
    return {"test": test, "window_start": start.isoformat(), "window_end": end.isoformat(),
            "evaluated_at": now.isoformat(timespec="seconds"), "evaluated_through": eff_end.isoformat(timespec="seconds"),
            "overall": overall, "thresholds": th, "window_file": window_file or "window.json",
            "interventions": interventions(q, test, start, eff_end),
            "criteria": {k: {"name": NAMES[k], "verdict": v[0], "measures": v[1]} for k, v in res.items()}}


def render_md(card: dict) -> str:
    lines = [f"# Unattended no-Grok test scorecard ({card['test']})", "",
             f"Window: {card['window_start']} to {card['window_end']} (ET). Evaluated {card['evaluated_at']} by the Mini (launchd), no Grok.",
             "", f"**Overall: {card['overall']}** (PASS only if all seven criteria PASS; BLOCKED counts as not passed)", "",
             f"Executor interventions in window: {len(card.get('interventions', []))} (listed below; they are not Grok-origin "
             "rows, so (g) can still PASS, but a criterion helped by an intervention is not fully unattended evidence).", "",
             "| | Criterion | Verdict |", "|---|---|---|"]
    for k, c in card["criteria"].items():
        lines.append(f"| {k} | {c['name']} | {c['verdict']} |")
    for k, c in card["criteria"].items():
        lines += ["", f"## ({k}) {c['name']}: {c['verdict']}", "", "```", json.dumps(c["measures"], indent=1, default=str), "```"]
    lines += ["", "## Interventions", "", "| time | component | action | reason | affects |", "|---|---|---|---|---|"]
    for r in card.get("interventions", []):
        lines.append("| " + " | ".join(str(r.get(k, "")).replace("|", "/") for k in
                                        ("time_et", "component", "action", "reason", "affects_criteria")) + " |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", default="unattended-test-1122")
    ap.add_argument("--no-gmail", action="store_true")
    ap.add_argument("--stop-window", action="store_true", help="remove state/ENDURANCE_NO_GROK first (window end)")
    ap.add_argument("--only-date", default="", help="exit 0 without doing anything unless today is this YYYY-MM-DD")
    ap.add_argument("--window-file", default="", help="score this window instead (e.g. state/verdict_window.json)")
    ap.add_argument("--out-name", default="SCORECARD", help="output basename, e.g. VERDICT_WINDOW_SCORECARD")
    ap.add_argument("--verdict-window", action="store_true", help="use the scaled 2.5 h verdict-window thresholds")
    a = ap.parse_args(argv)
    q = QUEUE
    if a.only_date and dt.datetime.now(ET).strftime("%Y-%m-%d") != a.only_date:
        return 0
    out = q / "reports" / a.test
    out.mkdir(parents=True, exist_ok=True)
    if a.stop_window:
        try:
            (q / "state" / "ENDURANCE_NO_GROK").unlink()
        except OSError:
            pass
    card = evaluate(q, a.test, gmail=not a.no_gmail, window_file=a.window_file,
                    thresholds=VERDICT_WINDOW_THRESHOLDS if a.verdict_window else None)
    for name, text in ((f"{a.out_name}.json", json.dumps(card, indent=1, default=str) + "\n"), (f"{a.out_name}.md", render_md(card))):
        tmp = out / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out / name)
    try:
        with open(q / "events.log", "a", encoding="utf-8") as fh:
            fh.write(f"{dt.datetime.now(ET):%Y-%m-%d %H:%M:%S} ET\twatchdog\tunattended-test-scorecard\t{a.test} {a.out_name} overall={card['overall']} "
                     + " ".join(f"{k}={v['verdict']}" for k, v in card["criteria"].items()) + "\n")
    except OSError:
        pass
    print(card["overall"], " ".join(f"{k}={v['verdict']}" for k, v in card["criteria"].items()))
    return 0 if card["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
