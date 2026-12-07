#!/usr/bin/env python3
"""Inbound communications coverage check (Rodney, Dec 4 2026 7:35 PM ET, area 7; doc: docs/COMMS_COVERAGE_20261204.md).

Why it exists: today's audit found that the channel watchers could be green while inbound messages sat unhandled:
the headless LinkedIn reader recorded truncated reads (4 to 7 of 40 threads) as clean reads, the SLA ledger only knew
threads that already had an outreach row, and nothing compared the enumerated live inbox against any handling record.
This check reads local evidence only (no sends, no browser, no model calls, never deletes) and does three things:

  1. Per channel: what watches it, when it last ran OK, how old that evidence is, and a status (ok, warn, stale).
  2. LinkedIn handling gap: every reply-needed live thread with NO newer handling record (resolution, staged task,
     no-reply mark) is listed with sender and waiting hours only.
  3. Drops one routine JSON item per open finding into state/health-sweep/inbox/ (health_sweep.py check_inbox
     folds them into the daily digest; they are never severe on their own). Re-emits only when the finding changes
     or after 24 h, so the 15 minute cadence never floods the sweep.

  comms_coverage.py [--queue DIR] [--dry-run] [--json]
Output: state/comms-coverage-sweep.json (full table). Exit 0 always unless the queue is unreadable.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
HERE = Path(__file__).resolve().parent
QUEUE_DEFAULT = Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue"))
sys.path.insert(0, str(HERE))

# Cadence of each watcher (seconds) and how many missed passes make it stale.
LINKEDIN_READER_EVERY = 1800
EMAIL_SLA_EVERY = 7200
CALENDAR_SYNC_EVERY = 300
MEETING_GUARD_EVERY = 120
SLACK_WATCH_EVERY = 120
STALE_FACTOR = 2.5
LI_UNHANDLED_WARN_H = 4.0     # reply-needed LinkedIn thread with no handling record after this long
LI_UNHANDLED_HIGH_H = 18.0    # SLA is 24 h, escalate at 20 h; this is the early flag
EMAIL_OVER_SLA_H = 24.0
REEMIT_AFTER_S = 24 * 3600


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def _age_s(p: Path) -> float | None:
    try:
        return time.time() - p.stat().st_mtime
    except OSError:
        return None


def _fmt_age(s: float | None) -> str:
    if s is None:
        return "no evidence"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    return f"{s / 3600:.1f} h ago"


def _mtime_et(p: Path) -> str:
    try:
        return dt.datetime.fromtimestamp(p.stat().st_mtime, ET).strftime("%Y-%m-%d %H:%M ET")
    except OSError:
        return ""


def _status(age: float | None, every: int) -> str:
    if age is None:
        return "stale"
    if age <= every * STALE_FACTOR:
        return "ok"
    return "stale"


def _jload(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ LinkedIn
def linkedin_handling_gap(queue: Path, now: dt.datetime | None = None) -> list[dict]:
    """Reply-needed live threads with no handling record newer than their last message. Sender and hours only."""
    now = now or now_et()
    live = _jload(queue / "state" / "linkedin-inbox-live.json") or {}
    rows = [r for r in (live.get("unanswered") or []) if r.get("reply_needed", True)]
    res: dict = {}
    try:
        from stage_linkedin_instinct_replies import load_resolutions, conversation_key
        res = load_resolutions(queue)
    except Exception:  # noqa: BLE001
        conversation_key = None  # type: ignore[assignment]
    try:
        from linkedin_inbox_reader import list_time_to_dt
    except Exception:  # noqa: BLE001
        list_time_to_dt = None  # type: ignore[assignment]
    staged_at: dict = {}   # conversation_key -> latest staging time (ET, 'YYYY-MM-DD HH:MM'); a staging older than their message does not count
    try:
        with open(queue / "linkedin-instinct-staged.tsv", encoding="utf-8", errors="replace") as fh:
            for rec in csv.DictReader(fh, delimiter="\t"):
                k = (rec.get("conversation_key") or "").strip()
                t = (rec.get("staged_at_et") or "").replace(" ET", "")[:16]
                if k and t > staged_at.get(k, ""):
                    staged_at[k] = t
    except OSError:
        pass
    out = []
    for r in rows:
        url = r.get("thread_url") or ""
        theirs = list_time_to_dt(r.get("last_from_them") or "", now) if list_time_to_dt else None
        handled = ""
        key = ""
        if conversation_key and url:
            try:
                key = conversation_key({"link": url})
            except Exception:  # noqa: BLE001
                key = ""
        rec = res.get(key) if key else None
        if rec and theirs is not None:
            done = (rec.get("resolved_at_et") or "").replace(" ET", "")[:16]
            if done and done >= theirs.strftime("%Y-%m-%d %H:%M"):
                handled = "resolution " + (rec.get("verdict") or "")
        if not handled and key and theirs is not None and staged_at.get(key, "") >= theirs.strftime("%Y-%m-%d %H:%M"):
            handled = "staged"
        if handled:
            continue
        try:
            wait = float(r.get("waiting_hours") or 0)
        except ValueError:
            wait = 0.0
        out.append({"name": r.get("name") or "", "waiting_hours": wait, "last_from_them": r.get("last_from_them") or "",
                    "carried": bool(r.get("carried_from_previous_read")), "reason": r.get("reply_reason") or ""})
    return sorted(out, key=lambda x: -x["waiting_hours"])


def check_linkedin(queue: Path, now: dt.datetime) -> tuple[dict, list[dict]]:
    log = queue / "state" / "linkedin-inbox-reader.log"
    last_ok, last_line, partial_streak = "", "", 0
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
        for ln in reversed(lines):
            parts = ln.split("\t")
            if len(parts) > 1 and parts[1] in ("ok", "partial", "failed", "skipped"):
                last_line = last_line or ln
                if parts[1] == "ok" and not last_ok:
                    last_ok = parts[0]
        for ln in reversed(lines):
            if "\tpartial\t" in ln:
                partial_streak += 1
            else:
                break
    except OSError:
        pass
    hb = queue / "state" / "linkedin-last-read.txt"
    age = _age_s(hb)
    status = _status(age, LINKEDIN_READER_EVERY)
    gap = linkedin_handling_gap(queue, now)
    findings = []
    if status != "ok":
        findings.append({"key": "li-reader-stale", "title": f"LinkedIn reader heartbeat is {_fmt_age(age)} (expected every 30 min)",
                         "detail": "tools/linkedin_inbox_reader.py (launchd linkedin-inbox-read). Check state/linkedin-inbox-reader.log and Chrome."})
    if partial_streak:
        findings.append({"key": "li-reader-partial", "title": f"LinkedIn reader: last {partial_streak} read(s) truncated",
                         "detail": "Heartbeat is not refreshed on a truncated read; the previous unanswered list is carried forward."})
    warn = [g for g in gap if g["waiting_hours"] >= LI_UNHANDLED_WARN_H]
    if warn:
        names = ", ".join(f"{g['name']} ({g['waiting_hours']:.0f} h)" for g in warn[:12])
        findings.append({"key": "li-unhandled", "title": f"{len(warn)} LinkedIn thread(s) waiting on a reply with no handling record: {names}",
                         "detail": "From the live inbox read. No auto reply is staged for these; Instinct owns non-recruiter replies and recruiter or hiring threads are drafts for Rodney. List only, nothing was sent."})
    info = {"channel": "LinkedIn messages", "watcher": "launchd linkedin-inbox-read (headless agent-parallel Chrome, every 30 min) + linkedin-reply-sla (2 h ledger)",
            "last_ok": last_ok or _mtime_et(hb), "evidence_age": _fmt_age(age), "status": status,
            "latency": "30 min read, 2 h ledger; reader alerts at 12 h waiting",
            "failure": "reader retries after a profile restart, raises ALERT-LINKEDIN-READ-FAILED / -AUTH; heartbeat goes stale -> ALERT-LINKEDIN-STALE at 8 h",
            "unhandled": len(gap), "unhandled_over_warn": len(warn), "partial_streak": partial_streak}
    return info, findings


# ------------------------------------------------------------------ the other channels
def check_email(queue: Path, now: dt.datetime) -> tuple[dict, list[dict]]:
    cov = (_jload(queue / "state" / "comms-coverage.json") or {}).get("email") or {}
    ledger = queue / "email-reply-sla.stdout.log"
    age = _age_s(ledger)
    status = _status(age, EMAIL_SLA_EVERY)
    findings = []
    over = []
    try:
        with open(queue / "email-reply-sla.tsv", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                try:
                    w = float(r.get("waiting_hours") or 0)
                except ValueError:
                    continue
                if (r.get("status") in ("waiting", "escalated")) and w >= EMAIL_OVER_SLA_H and (r.get("route") or r.get("owner")) and \
                        "quiet warm intro" not in (r.get("notes") or "") and "courtesy" in (r.get("notes") or "").lower():
                    over.append((r.get("person") or r.get("email") or "?", (r.get("company") or "")[:20], w, r.get("owner") or ""))
    except OSError:
        pass
    if status != "ok":
        findings.append({"key": "email-sla-stale", "title": f"Email SLA pass is {_fmt_age(age)} (expected every 2 h)", "detail": "launchd email-reply-sla"})
    if over:
        names = ", ".join(f"{n} {c} ({w:.0f} h, owner {o})" for n, c, w, o in over[:6])
        findings.append({"key": "email-over-24h", "title": f"{len(over)} inbound email thread(s) past the 24 h reply SLA with a reply still owed: {names}",
                         "detail": "Rows with owner send-allowed stay unsent until a send path runs; owner Rodney rows are drafts or holds."})
    info = {"channel": "Gmail", "watcher": "Mini launchd email-reply-sla (2 h) reading Gmail snapshots; Grok Bot routines 'Gmail incoming reply pilot' (event driven) and 'Outreach reply watch' (platform side, not visible from the Mini)",
            "last_ok": cov.get("audited_at") or _mtime_et(ledger), "evidence_age": _fmt_age(age), "status": status,
            "latency": "event driven on the platform side; 2 h on the Mini ledger", "failure": "ledger goes stale, ALERT-EMAIL-SLA-STALE; dropped_by_filters recorded per pass in state/email-sla-drops.tsv",
            "over_24h": len(over)}
    return info, findings


def check_calendar(queue: Path, now: dt.datetime) -> tuple[dict, list[dict]]:
    busy = queue / "state" / "calendar-busy.json"
    mg = queue / "tools" / "meeting_guard.log"
    fetched = (_jload(busy) or {}).get("fetched_at") or ""
    try:
        fa = dt.datetime.fromisoformat(fetched).timestamp()
        cal_age = time.time() - fa
    except (ValueError, TypeError):
        cal_age = _age_s(busy)
    # The guard only logs while an event is in its window, so the log mtime is not a heartbeat (false alarm 20:16 ET Dec 4).
    # It now touches state/meeting-guard-last-run every pass; fall back to the log only until the first pass writes it.
    hbf = queue / "state" / "meeting-guard-last-run"
    mg_age = _age_s(hbf) if hbf.exists() else _age_s(mg)
    findings = []
    st = "ok"
    if cal_age is None or cal_age > CALENDAR_SYNC_EVERY * 4:
        st = "stale"
        findings.append({"key": "calendar-snapshot-stale", "title": f"Calendar snapshot is {_fmt_age(cal_age)} old (sync every 5 min)",
                         "detail": "Conflict checks and the meeting guard read this snapshot; launchd calendar-refresh owns it.", "category": "calendar"})
    if mg_age is None or mg_age > MEETING_GUARD_EVERY * 5:
        st = "stale"
        findings.append({"key": "meeting-guard-stale", "title": f"Meeting guard last ran {_fmt_age(mg_age)} (every 2 min)",
                         "detail": "launchd meetingguard; without it a call can start with the Mini still using the computer."})
    info = {"channel": "Google Calendar invites and meeting guard", "watcher": "launchd calendar-refresh (calendar_local_sync, 5 min), meetingguard (2 min), meeting-pause-sync (30 min), calendar_invite_guard on every create",
            "last_ok": fetched or _mtime_et(busy), "evidence_age": _fmt_age(cal_age), "status": st, "latency": "5 min snapshot, 2 min guard",
            "failure": "stale snapshot fails closed in scheduling.assert_no_conflict; health_sweep flags a snapshot over 3 h"}
    return info, findings


def check_slack(queue: Path, now: dt.datetime) -> tuple[dict, list[dict]]:
    st_files = [queue / "state" / "slack-alerts-watch.json", queue / "state" / "slack-ci-watch.json"]
    ages = [_age_s(p) for p in st_files]
    worst = max([a for a in ages if a is not None] or [None]) if any(a is not None for a in ages) else None
    status = _status(worst, SLACK_WATCH_EVERY * 4)
    findings = []
    if status != "ok":
        findings.append({"key": "slack-watch-stale", "title": f"Slack outbound watchers last wrote state {_fmt_age(worst)}", "detail": "launchd slack-alerts-watch and slack-ci-watch"})
    info = {"channel": "Slack (#needs-rodney C0CMW7XT85N, #alerts, #ci-and-prs)", "watcher": "Mini launchd slack-alerts-watch (2 min) and slack-ci-watch (3 min) are OUTBOUND only; inbound replies and reactions are heard by the Grok Bot Slack control panel routine (platform side). No listener hears Slack DMs.",
            "last_ok": _mtime_et(st_files[0]), "evidence_age": _fmt_age(worst), "status": status, "latency": "reaction or reply to routine wake: seconds to minutes (platform); DMs: none",
            "failure": "watcher state goes stale; slack_post falls back to iMessage rodney-self; rate cap holds posts for the 8 AM and 6 PM digests"}
    return info, findings


def check_imessage(queue: Path, now: dt.datetime) -> tuple[dict, list[dict]]:
    fda = queue / "fda-audit.log"
    last_ok = ""
    try:
        for ln in reversed(fda.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]):
            if "imsg" in ln and "status=ok" in ln:
                last_ok = ln.split("\t")[0]
                break
    except OSError:
        pass
    age = _age_s(fda)
    info = {"channel": "iMessage (Mini Messages and Instinct)", "watcher": "No scheduled watcher. imsg_read.py and imsg-read.sh read Instinct and Dots threads when an agent needs a reply or a DONE; chat.db is read-only. Texts from real people to the Mini's Messages are NOT read by any agent by design.",
            "last_ok": last_ok, "evidence_age": _fmt_age(age), "status": "ok" if age is not None and age < 6 * 3600 else "idle", "latency": "on demand (agent reads when it waits on Instinct)",
            "failure": "imsg_read exits 2 if Full Disk Access is lost; send_text.py falls back to the 313 provider number only when it is configured (not yet)"}
    return info, []


def check_static(name: str, watcher: str, last_ok: str, latency: str, failure: str, status: str = "gap") -> dict:
    return {"channel": name, "watcher": watcher, "last_ok": last_ok, "evidence_age": "n/a", "status": status, "latency": latency, "failure": failure}


def run(queue: Path, dry_run: bool = False, now: dt.datetime | None = None) -> dict:
    queue = Path(queue)
    now = now or now_et()
    table, findings = [], []
    for fn in (check_linkedin, check_email, check_slack, check_imessage, check_calendar):
        try:
            info, f = fn(queue, now)
        except Exception as exc:  # noqa: BLE001
            info, f = {"channel": fn.__name__, "status": "error", "failure": f"check crashed: {type(exc).__name__}"}, [
                {"key": f"{fn.__name__}-crash", "title": f"comms_coverage {fn.__name__} crashed: {type(exc).__name__}", "detail": str(exc)[:200]}]
        table.append(info)
        findings += f
    table.append(check_static("X DMs", "No Mini watcher. Read on demand through the X connector (Grok Bot side).", "2026-12-04 19:55 ET read: 0 conversations active in 72 h; pending message requests exist and were not opened (reading marks them delivered)",
                              "none scheduled", "unwatched: a DM is seen only when someone checks"))
    table.append(check_static("Calendly bookings", "No Mini watcher. Bookings arrive as Gmail and Google Calendar events, so the Gmail and calendar watchers cover them.", "2026-12-04 19:55 ET read: 0 scheduled events Dec 1 to Dec 14",
                              "Gmail and calendar latency", "no separate failure signal; Calendly profile and availability are set to America/Los_Angeles", status="covered-indirectly"))
    table.append(check_static("Phone calls, voicemail and the 313 number", "No watcher. Rodney's carrier voicemail is on his phone only. The 313 provider number is not live yet (COS-291 Twilio setup is blocked or yielding to Rodney using the Mini).",
                              "n/a", "n/a", "no inbound number exists yet; nothing to fail", status="gap"))
    out = {"generated_at_et": now.strftime("%Y-%m-%d %H:%M ET"), "channels": table, "findings": findings}
    try:
        import comms_scorecard
        sc = comms_scorecard.run(queue, dry_run=dry_run, now=now)
        out["scorecard"] = sc["summary"]
        if not dry_run:
            _emit_newly_red(queue, sc, now)
    except Exception as exc:  # noqa: BLE001  the sweep must never die because the scorecard did; the stale file turns the dashboard card red
        out["scorecard_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
        findings.append({"key": "scorecard-crash", "title": "comms_scorecard crashed: " + type(exc).__name__, "detail": str(exc)[:200]})
    if not dry_run:
        _emit(queue, findings, now)
        p = queue / "state" / "comms-coverage-sweep.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
        tmp.replace(p)
    return out


def _emit(queue: Path, findings: list[dict], now: dt.datetime) -> int:
    """One inbox JSON per changed finding; unchanged findings re-emit after 24 h only."""
    sp = queue / "state" / "comms-coverage-emitted.json"
    seen = _jload(sp) or {}
    inbox = queue / "state" / "health-sweep" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    n = 0
    live_keys = set()
    for f in findings:
        live_keys.add(f["key"])
        fp = hashlib.sha1((f["title"]).encode()).hexdigest()[:12]
        rec = seen.get(f["key"]) or {}
        if rec.get("fp") == fp and time.time() - rec.get("at", 0) < REEMIT_AFTER_S:
            continue
        body = {"id": "comms:" + f["key"], "source": "comms-coverage", "title": f["title"], "detail": f.get("detail", ""),
                "category": f.get("category"), "auto": ""}
        (inbox / f"comms-{f['key']}-{now.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(body), encoding="utf-8")
        seen[f["key"]] = {"fp": fp, "at": time.time()}
        n += 1
    for k in list(seen):
        if k not in live_keys:
            seen.pop(k)   # resolved: a recurrence alerts again
    sp.write_text(json.dumps(seen), encoding="utf-8")
    return n


ALERT_EXEMPT = {"number_313"}   # known gap tracked as COS-291; stays red on the scorecard but does not page


def _emit_newly_red(queue: Path, sc: dict, now: dt.datetime) -> int:
    """One forced-severity health-sweep item per channel that NEWLY turned red (transition, not level).
    category 'outward': an unanswered or unwatched inbound channel is a communication failure to people outside.
    The health sweep dedupes id+fingerprint for 24 h and posts severe items to #needs-rodney."""
    inbox = queue / "state" / "health-sweep" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    n = 0
    for c in sc["channels"]:
        if c["id"] not in sc.get("newly_red", []) or c["id"] in ALERT_EXEMPT:
            continue
        goals = ", ".join("%s %s (%.0f h)" % (g["who"], g["category"].replace("_", " "), g["wait_h"]) for g in c["goal_threads"][:4])
        body = {"id": "comms-red:" + c["id"], "source": "comms-scorecard", "category": "outward", "auto": "",
                "title": "Messaging channel turned RED: %s (%s)" % (c["channel"], "; ".join(c["reasons"])[:160]),
                "detail": "Goal threads first: %s. Scorecard: state/comms_scorecard.json. Nothing was sent." % (goals or "none")}
        (inbox / ("comms-red-%s-%s.json" % (c["id"], now.strftime("%Y%m%d-%H%M%S")))).write_text(json.dumps(body), encoding="utf-8")
        n += 1
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    out = run(Path(a.queue), dry_run=a.dry_run)
    if a.json:
        print(json.dumps(out, indent=1))
    else:
        for c in out["channels"]:
            print(f"{c.get('status','?'):>18}  {c.get('channel')}  last_ok={c.get('last_ok','')}  age={c.get('evidence_age','')}")
        for f in out["findings"]:
            print("FINDING:", f["title"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
