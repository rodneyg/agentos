#!/usr/bin/env python3
"""Monthly bot reliability report from the delegation log (rules/DELEGATION_LOG_RULE.md, Dec 4 2026).

Reads state/delegation_log.tsv (latest revision per id), writes reports/reliability/YYYY-MM.md with
success rates per bot, per task_type and per bot x task_type (last 30 days and all time), top failure
reasons, routing recommendations and flags. Success rate = success / (success + partial + failed).

Flags: a bot failing the same task_type 3 times in a row, or under 50 percent over 5 or more finished
tasks. Each NEW flag (deduped in state/reliability_flags.json) automatically:
  1. appends a review item to state/reliability_reviews.md (Chief of Staff reviews it),
  2. appends a JSON line to state/security_anomalies.jsonl, which tools/action_log_check.py reports as
     an anomaly so the adaptive security path does an access review of that bot,
  3. asks Rodney through tools/needs_rodney_guard.py append (the only sanctioned route to #needs-rodney);
     if the gate is unavailable or rejects it, the ask is queued in state/needs_rodney_pending.tsv.

Usage:
  reliability_report.py [--month YYYY-MM] [--queue PATH] [--no-notify] [--stdout]
  reliability_report.py flags [--no-notify]     only evaluate and raise flags
Read only toward every outside service; it never deletes anything.
"""
import argparse, json, os, subprocess, sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegation_log as dl

FIN = dl.FINISHED


def parse_dt(s):
    for f in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:16] if f.endswith("%M") else s[:10], f)
        except (ValueError, TypeError):
            pass
    return None


def rate(rows):
    fin = [r for r in rows if r["outcome"] in FIN]
    if not fin:
        return None, 0
    return sum(r["outcome"] == "success" for r in fin) / len(fin), len(fin)


def fmt(rt):
    r, n = rt
    return "n/a (0)" if r is None else f"{r*100:.0f}% ({n})"


def recommend_bot(cur, task_type, min_finished=3):
    """The routing sentence of rules/DELEGATION_LOG_RULE.md as code: the bot with the best all-time success rate for
    this task_type among bots with at least min_finished finished tasks (ties go to more finished tasks). Returns
    {"bot", "rate", "finished"} or None, and None means follow the easiest-path rule. Pure function."""
    by_bot = defaultdict(list)
    for r in cur:
        if r["task_type"] == task_type:
            by_bot[r["bot"]].append(r)
    ok = []
    for bot, rows in by_bot.items():
        rt, n = rate(rows)
        if rt is not None and n >= min_finished:
            ok.append((rt, n, bot))
    if not ok:
        return None
    rt, n, bot = sorted(ok, key=lambda x: (x[0], x[1]), reverse=True)[0]
    return {"bot": bot, "rate": round(rt, 3), "finished": n}


def compute_flags(cur):
    flags = []
    by_bt = defaultdict(list)
    by_b = defaultdict(list)
    for r in sorted(cur, key=lambda r: (r["date_et"], int(r["id"][2:]))):
        if r["outcome"] in FIN:
            by_bt[(r["bot"], r["task_type"])].append(r)
            by_b[r["bot"]].append(r)
    for (bot, tt), rows in by_bt.items():
        streak = 0
        for r in rows:
            streak = streak + 1 if r["outcome"] == "failed" else 0
        if streak >= 3:
            ids = [r["id"] for r in rows[-streak:]]
            flags.append({"key": f"streak|{bot}|{tt}|{ids[-1]}", "bot": bot, "task_type": tt,
                          "kind": "3 consecutive failures",
                          "detail": f"{bot} failed {tt} {streak} times in a row ({', '.join(ids)})"})
    for bot, rows in by_b.items():
        r, n = rate(rows)
        if n >= 5 and r < 0.5:
            flags.append({"key": f"low|{bot}|{n}", "bot": bot, "task_type": "*", "kind": "under 50 percent",
                          "detail": f"{bot} success rate {r*100:.0f}% over {n} finished tasks"})
    for (bot, tt), rows in by_bt.items():
        r, n = rate(rows)
        if n >= 5 and r < 0.5:
            flags.append({"key": f"low|{bot}|{tt}|{n}", "bot": bot, "task_type": tt, "kind": "under 50 percent",
                          "detail": f"{bot} success rate on {tt} is {r*100:.0f}% over {n} finished tasks"})
    return flags


def notify_rodney(q, f):
    guard = q / "tools" / "needs_rodney_guard.py"
    question = (f"Keep investing in {f['bot']} for {f['task_type']}? Reliability flag: {f['detail']}. "
                "Options: keep, retrain or reroute that task type, or retire the bot for it.")
    ctx = "Automatic from tools/reliability_report.py (rules/DELEGATION_LOG_RULE.md). Review: state/reliability_reviews.md"
    if guard.exists():
        try:
            p = subprocess.run([sys.executable, str(guard), "--queue", str(q), "append", "--task", "delegation-log",
                                "--agent", "Chief of Staff", "--question", question, "--context", ctx],
                               capture_output=True, text=True, timeout=120)
            if p.returncode == 0:
                return "needs-rodney gate"
        except Exception:
            pass
    pend = q / "state" / "needs_rodney_pending.tsv"
    new = not pend.exists()
    with open(pend, "a", encoding="utf-8") as fh:
        if new:
            fh.write("queued_at\tsource\tquestion\tcontext\n")
        fh.write(f"{dl.now_et()}\treliability_report\t{question}\t{ctx}\n")
    return "queued in state/needs_rodney_pending.tsv"


def raise_flags(q, notify=True, cur=None):
    q = Path(q)
    cur = cur if cur is not None else dl.current(dl.read_rows(q))
    flags = compute_flags(cur)
    sp = q / "state" / "reliability_flags.json"
    seen = json.loads(sp.read_text()) if sp.exists() else {}
    new = [f for f in flags if f["key"] not in seen]
    for f in new:
        ts = dl.now_et()
        route = notify_rodney(q, f) if notify else "notify skipped"
        with open(q / "state" / "reliability_reviews.md", "a", encoding="utf-8") as fh:
            if fh.tell() == 0:
                fh.write("# Reliability review items (automatic, rules/DELEGATION_LOG_RULE.md)\n\n"
                         "Each item needs a Chief of Staff review and an access review per rules/ADAPTIVE_SECURITY_RULE.md. Append only.\n\n")
            fh.write(f"- [ ] {ts} | {f['bot']} | {f['task_type']} | {f['kind']}: {f['detail']}. "
                     f"Actions: routing review, access review (runbooks/RECOVERY_RUNBOOK.md section D). Rodney: {route}.\n")
        with open(q / "state" / "security_anomalies.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                                 "source": "reliability_report", "bot": f["bot"], "kind": "RELIABILITY",
                                 "detail": f["detail"], "action": "access review"}) + "\n")
        seen[f["key"]] = ts
    sp.write_text(json.dumps(seen, indent=1))
    return flags, new


def build_report(cur, month, now):
    end = now
    start30 = end - timedelta(days=30)
    recent = [r for r in cur if (parse_dt(r["date_et"]) or end) >= start30]
    L = [f"# Bot reliability report {month}", "",
         f"Generated {now.strftime('%Y-%m-%d %H:%M')} ET by tools/reliability_report.py from state/delegation_log.tsv "
         f"(schema v{dl.SCHEMA_VERSION}, latest revision per task). Success rate = success / (success + partial + failed); "
         "number in parentheses is finished tasks.", ""]
    oc = Counter(r["outcome"] for r in cur)
    L += [f"Tasks logged: {len(cur)} ({', '.join(f'{k} {v}' for k, v in sorted(oc.items())) or 'none'}).", ""]

    def table(title, keyf):
        keys = sorted({keyf(r) for r in cur})
        L.extend([f"## {title}", "", "| Group | Last 30 days | All time |", "|---|---|---|"])
        for k in keys:
            L.append(f"| {k} | {fmt(rate([r for r in recent if keyf(r) == k]))} | {fmt(rate([r for r in cur if keyf(r) == k]))} |")
        if not keys:
            L.append("| none | | |")
        L.append("")
    table("By bot", lambda r: r["bot"])
    table("By task type", lambda r: r["task_type"])
    table("By bot and task type", lambda r: f"{r['bot']} x {r['task_type']}")

    L += ["## Top failure reasons", ""]
    fr = Counter((r["failure_reason"] or "unspecified").strip() for r in cur if r["outcome"] in ("failed", "partial"))
    L += [f"- {n}x {reason}" for reason, n in fr.most_common(10)] or ["- none yet"]
    L.append("")

    L += ["## Routing recommendations", "",
          "Prefer the bot with the best all-time rate for the task type, with at least 3 finished tasks; otherwise follow the easiest-path rule.", ""]
    by_tt = defaultdict(lambda: defaultdict(list))
    for r in cur:
        by_tt[r["task_type"]][r["bot"]].append(r)
    for tt in sorted(by_tt):
        cands = [(rate(rows), bot) for bot, rows in by_tt[tt].items()]
        ok = sorted([(c[0][0], c[0][1], c[1]) for c in cands if c[0][1] >= 3], reverse=True)
        if ok:
            L.append(f"- {tt}: route to {ok[0][2]} ({ok[0][0]*100:.0f}% over {ok[0][1]})")
        else:
            L.append(f"- {tt}: not enough finished tasks yet (need 3 for one bot); use the easiest path")
    L.append("")

    flags = compute_flags(cur)
    L += ["## Flags", ""]
    L += [f"- {f['kind']}: {f['detail']}. Review item and access review raised automatically." for f in flags] or ["- none"]
    L.append("")
    L += ["## Learned", ""]
    learned = [f"- {r['id']} {r['bot']}: {r['learned']}" for r in cur if r.get("learned")]
    L += learned[-15:] or ["- nothing yet"]
    L.append("")
    out = "\n".join(L)
    assert not dl.DASH_RE.search(out)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", default="report", choices=["report", "flags", "recommend"])
    ap.add_argument("--task-type", help="with mode recommend: print the best bot for this task_type (read only)")
    ap.add_argument("--queue"); ap.add_argument("--month")
    ap.add_argument("--no-notify", action="store_true"); ap.add_argument("--stdout", action="store_true")
    a = ap.parse_args(argv)
    q = dl.queue(a.queue)
    cur = dl.current(dl.read_rows(q))
    if a.mode == "recommend":
        rec = recommend_bot(cur, a.task_type or "")
        print(json.dumps(rec) if rec else "null")
        return 0 if rec else 1
    flags, new = raise_flags(q, notify=not a.no_notify, cur=cur)
    if a.mode == "flags":
        print(f"reliability flags: {len(flags)} total, {len(new)} new"); return 0
    now = datetime.now()
    month = a.month or now.strftime("%Y-%m")
    text = build_report(cur, month, now)
    if a.stdout:
        print(text); return 0
    d = q / "reports" / "reliability"; d.mkdir(parents=True, exist_ok=True)
    (d / f"{month}.md").write_text(text, encoding="utf-8")
    print(f"wrote reports/reliability/{month}.md ({len(flags)} flag(s), {len(new)} new)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
