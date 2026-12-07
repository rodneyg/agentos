#!/usr/bin/env python3
"""Bot action log anomaly check (ADAPTIVE_SECURITY_RULE, Dec 4 2026). READ ONLY.
Log: state/bot_actions.log, one JSON object per line:
  {"ts": "2026-12-04T17:30:00-05:00", "bot": "Codex", "tool": "Gmail", "action": "send", "target": "thread or id", "count": 1}
Never log a secret, password, code or message body. Flags any bot whose deletes or sends (by count) inside
any 10 minute window exceed the limits, and any bot using a tool not listed for it in
state/bot_access_register.csv. Exit 1 on an anomaly, 0 when clean. Changes nothing."""
import argparse, csv, json, os, sys
from datetime import datetime, timedelta
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
WINDOW = timedelta(minutes=10)
LIMITS = {"delete": 10, "send": 20, "share": 5, "permission_change": 3}
KIND = {"delete": "delete", "archive": "delete", "trash": "delete", "send": "send", "post": "send",
        "message": "send", "share": "share", "permission_change": "permission_change", "revoke": "permission_change"}

def load_actions(text):
    acts, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            r["_t"] = datetime.fromisoformat(r["ts"])
            acts.append(r)
        except (ValueError, KeyError):
            bad += 1
    return acts, bad

def load_register(text):
    reg = {}
    for r in csv.DictReader(text.splitlines()):
        reg[r["bot"].strip().lower()] = {t.strip().lower() for t in r["allowed_tools"].split(";") if t.strip()}
    return reg

def mass_actions(acts, limits=LIMITS):
    found = []
    by = {}
    for a in acts:
        k = KIND.get(str(a.get("action", "")).lower())
        if k:
            by.setdefault((a.get("bot", "?"), k), []).append(a)
    for (bot, k), rows in by.items():
        rows.sort(key=lambda r: r["_t"])
        lo, total = 0, 0
        for hi, r in enumerate(rows):
            total += int(r.get("count", 1))
            while r["_t"] - rows[lo]["_t"] > WINDOW:
                total -= int(rows[lo].get("count", 1)); lo += 1
            if total > limits[k]:
                found.append(f"MASS {k}: {bot} did {total} in 10 min ending {r['ts']} (limit {limits[k]})")
                break
    return found

def off_register(acts, reg):
    found = set()
    for a in acts:
        bot, tool = str(a.get("bot", "?")), str(a.get("tool", "?"))
        allowed = reg.get(bot.lower())
        if allowed is None:
            found.add(f"UNKNOWN BOT: {bot} is not in the bot access register")
        elif "*" not in allowed and tool.lower() not in allowed:
            found.add(f"UNEXPECTED ACCESS: {bot} used {tool}, not in its allowed tools")
    return sorted(found)

def reliability_anomalies(text):
    """Open reliability flags written by tools/reliability_report.py (DELEGATION_LOG_RULE): a bot that
    keeps failing a task type gets an access review, so it surfaces here as a security anomaly."""
    open_, done = [], set()
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("kind") != "RELIABILITY":
            continue
        key = (r.get("bot", "?"), r.get("detail", ""))
        if r.get("resolved"):
            done.add(key)
        else:
            open_.append(key)
    return [f"RELIABILITY: {b}: {d} (access review)" for b, d in dict.fromkeys(open_) if (b, d) not in done]

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=str(Q / "state" / "bot_actions.log"))
    ap.add_argument("--register", default=str(Q / "state" / "bot_access_register.csv"))
    ap.add_argument("--anomalies", default=str(Q / "state" / "security_anomalies.jsonl"))
    a = ap.parse_args(argv)
    lp = Path(a.log)
    acts, bad = load_actions(lp.read_text(encoding="utf-8") if lp.exists() else "")
    reg = load_register(Path(a.register).read_text(encoding="utf-8"))
    found = mass_actions(acts) + off_register(acts, reg)
    anp = Path(a.anomalies)
    if anp.exists():
        found += reliability_anomalies(anp.read_text(encoding="utf-8"))
    if bad:
        found.append(f"MALFORMED: {bad} log line(s) could not be read")
    for f in found:
        print(f)
    print(f"action_log_check: {len(acts)} action(s), {len(found)} anomaly(ies)")
    return 1 if found else 0

if __name__ == "__main__":
    sys.exit(main())
