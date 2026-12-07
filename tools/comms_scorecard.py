#!/usr/bin/env python3
"""Messaging scorecard: prove inbound coverage per channel, goal threads first (Rodney, Dec 4 2026 8:03 PM ET).

Why it exists: "the watchers are running" is a claim. Rodney asked how he can be SURE messaging is covered
against his goals, so every 15 minutes (comms_coverage.py calls this) we write state/comms_scorecard.json with, per
channel: the watcher's last successful check, how many threads wait on a reply, the oldest wait in hours, the threads
tied to goals (jobs and recruiters, active interviews, revenue and buyers, investors) listed first, and a
red / amber / green verdict:

  RED    the watcher evidence is older than 2x its interval, OR a goal thread has waited over 12 h, OR the channel has no watcher.
  AMBER  stale between 1x and 2x, OR threads wait but their content is not read by design, OR a non-goal thread is over 24 h.
  GREEN  none of the above.

Evidence sources: Mini state files for what the Mini watches (LinkedIn, calendar, Gmail SLA ledger, Messages metadata);
state/platform-checks/<channel>.json for channels only the platform side can read (Gmail connector, Slack, X, Calendly),
written by tools/platform_check_record.py. A platform channel with no recent record is RED, never assumed fine.
Read-only: sends nothing, opens no message request, reads no iMessage content (counts and ages only).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
GOAL_RED_H = 12.0
OTHER_AMBER_H = 24.0

# channel id -> (display name, expected check interval in minutes)
CHANNELS = {
    "linkedin": ("LinkedIn", 30),
    "gmail": ("Gmail", 60),
    "slack": ("Slack", 120),
    "imessage": ("iMessage", 15),
    "x_dms": ("X DMs", 180),
    "calendly": ("Calendly", 240),
    "calendar_invites": ("Calendar invites", 10),
    "number_313": ("313 number", 0),
}
PLATFORM = {"gmail": 60, "slack": 60, "x_dms": 180, "calendly": 240}   # max age (min) of a platform-check record before it is stale

# How each channel's "last check" is proven. A job's own log mtime is NOT an allowed kind: logs that only write on events
# (meeting guard) or ledgers that read an old snapshot (Gmail SLA) look alive while covering nothing (L-0016 and the Dec 4 8:1x ET repeats).
EVIDENCE_KIND = {"linkedin": "complete_read_heartbeat", "gmail": "data_as_of", "slack": "platform_record", "x_dms": "platform_record",
                 "calendly": "platform_record", "imessage": "live_metadata_read", "calendar_invites": "data_as_of", "number_313": "none"}
ALLOWED_EVIDENCE = {"complete_read_heartbeat", "data_as_of", "platform_record", "live_metadata_read", "none"}

# Goal taxonomy. Order is priority: an active interview outranks a generic job thread. state/comms_goals.json overrides.
GOAL_PATTERNS = {
    "active_interview": r"company-13|company-04|company-06|company-11|company-10|company-14|company-05|company-07|company-01|company-02|company-03|company-08 health|formerco|partnerco|take-?home|trial|interview|hiring manager",
    "jobs_recruiters": r"recruit|talent|hiring|staff engineer|principal|your cv|resume|résumé|job opening|role at|position",
    "revenue_buyers": r"proposal|quote|pricing|purchase|buyer|contract|invoice|rfp|upwork|per month|retainer|budget|consult(ing)? (call|project)|engagement|checkout|subscription",
    "investors": r"investor|venture|capital|\bvc\b|angel|seed round|fund\b|term sheet",
}
GOAL_RANK = {"active_interview": 0, "jobs_recruiters": 1, "revenue_buyers": 2, "investors": 3}


def _patterns(queue: Path) -> dict:
    pats = dict(GOAL_PATTERNS)
    try:
        extra = json.loads((queue / "state" / "comms_goals.json").read_text(encoding="utf-8"))
        for k, v in (extra.get("patterns") or {}).items():
            if k in pats and isinstance(v, str):
                pats[k] = v
    except (OSError, ValueError):
        pass
    return pats


def goal_tag(text: str, patterns: dict | None = None, kind: str = "") -> str:
    """Best-fit goal category for free text (headline, subject, gist), or '' when the thread is not tied to a goal."""
    pats = patterns or GOAL_PATTERNS
    if kind == "investor":
        return "investors"
    for cat in sorted(pats, key=lambda c: GOAL_RANK.get(c, 9)):
        if re.search(pats[cat], text or "", re.I):
            return cat
    if kind == "economic":
        return "revenue_buyers"
    return ""


def mail_date(text: str) -> dt.datetime | None:
    s = (text or "").replace("\u202f", " ").replace("\u00a0", " ").strip()
    for fmt in ("%a, %b %d, %Y, %I:%M %p", "%b %d, %Y, %I:%M %p"):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def handled_marks(queue: Path) -> dict:
    """state/comms-no-reply-needed.tsv: thread_id, who, reason, marked_at_et, verified_by. A mark holds until a NEWER message arrives
    (a thread is dropped from waiting only if its last message is not newer than the mark)."""
    out: dict = {}
    try:
        with open(queue / "state" / "comms-no-reply-needed.tsv", encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                ts = _parse_et(r.get("marked_at_et") or "")
                if r.get("thread_id") and ts:
                    out[r["thread_id"]] = (ts, r.get("reason", ""))
    except OSError:
        pass
    return out


def _jload(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _parse_et(s: str) -> float | None:
    for fmt in ("%Y-%m-%d %H:%M ET", "%Y-%m-%d %H:%M:%S ET"):
        try:
            return dt.datetime.strptime(s.strip(), fmt).replace(tzinfo=ET).timestamp()
        except (ValueError, AttributeError):
            continue
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except (ValueError, TypeError):
        return None


def _mtime(p: Path) -> float | None:
    try:
        return p.stat().st_mtime
    except OSError:
        return None


def _et(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(ts, ET).strftime("%Y-%m-%d %H:%M ET") if ts else ""


def _rag(ch: dict, interval_min: int, now_ts: float) -> None:
    """Fill ch['rag'] and ch['reasons'] from last_check_ts, goal waits and flags. Pure function of the dict."""
    reasons, rag = [], "green"

    def bump(level: str, why: str) -> None:
        nonlocal rag
        order = {"green": 0, "amber": 1, "red": 2}
        if order[level] > order[rag]:
            rag = level
        reasons.append(why)

    if ch.get("no_watcher"):
        bump("red", "no watcher")
    else:
        ts = ch.get("last_check_ts")
        if ts is None:
            bump("red", "no evidence of any successful check")
        else:
            age = (now_ts - ts) / 60.0
            ch["last_check_age_min"] = round(age, 1)
            if age > 2 * interval_min:
                bump("red", "watcher evidence %d min old, over 2x its %d min interval" % (age, interval_min))
            elif age > interval_min * 1.0 + 1:
                bump("amber", "watcher evidence %d min old, over its %d min interval" % (age, interval_min))
    goal_over = [g for g in ch.get("goal_threads", []) if g.get("wait_h", 0) > GOAL_RED_H]
    if goal_over:
        bump("red", "%d goal thread(s) waiting over %d h" % (len(goal_over), GOAL_RED_H))
    if ch.get("oldest_wait_h", 0) > OTHER_AMBER_H and not goal_over:
        bump("amber", "a thread has waited %.0f h" % ch["oldest_wait_h"])
    if ch.get("stalled_handoffs"):
        bump("amber", "%d Instinct reply handoff(s) stalled (sent without DONE or never sent)" % ch["stalled_handoffs"])
    if ch.get("handling_gap"):
        bump("amber", "%d reply-needed thread(s) over 4 h have no handling record (nobody owns the reply yet)" % ch.get("unhandled_over_4h", 0))
    if ch.get("content_unread_by_design") and ch.get("waiting", 0) > 0:
        bump("amber", "%d thread(s) await a reply but content is not read by design, goal share unknown" % ch["waiting"])
    ch["rag"], ch["reasons"] = rag, reasons
    ch["goal_over_12h"] = len(goal_over)


def _goal_sorted(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda g: (GOAL_RANK.get(g.get("category"), 9), -g.get("wait_h", 0)))


def _platform(queue: Path, ch_id: str, now_ts: float) -> dict:
    """Record written by tools/platform_check_record.py from the platform side (connector reads)."""
    rec = _jload(queue / "state" / "platform-checks" / f"{ch_id}.json") or {}
    ts = _parse_et(rec.get("checked_at_et", "")) if rec else None
    if ts is not None and now_ts - ts > PLATFORM.get(ch_id, 120) * 60 * 2:
        rec["stale_record"] = True
    return rec


def _ch(ch_id: str, **kw) -> dict:
    name, interval = CHANNELS[ch_id]
    d = {"id": ch_id, "channel": name, "interval_min": interval, "waiting": 0, "oldest_wait_h": 0.0, "goal_threads": []}
    d.update(kw)
    return d


def build(queue: Path, now: dt.datetime | None = None, imsg: dict | None = None) -> dict:
    queue = Path(queue)
    now = now or dt.datetime.now(ET)
    now_ts = now.timestamp()
    pats = _patterns(queue)
    chans: list[dict] = []

    # ---- LinkedIn (Mini reader, headless profile)
    live = _jload(queue / "state" / "linkedin-inbox-live.json") or {}
    hb = _mtime(queue / "state" / "linkedin-last-read.txt")
    rows = [r for r in (live.get("unanswered") or []) if r.get("reply_needed", True)]
    items = []
    for r in rows:
        try:
            w = float(r.get("waiting_hours") or 0)
        except ValueError:
            w = 0.0
        cat = goal_tag("%s %s" % (r.get("headline", ""), r.get("gist", "")), pats)
        items.append({"who": r.get("name", ""), "category": cat, "wait_h": w})
    li = _ch("linkedin", watcher="launchd linkedin-inbox-read, headless Chrome, 30 min; heartbeat only on a complete read",
             last_check_ts=hb, waiting=len(items), oldest_wait_h=max([i["wait_h"] for i in items] or [0.0]),
             goal_threads=_goal_sorted([i for i in items if i["category"]]), evidence="state/linkedin-inbox-live.json + linkedin-last-read.txt",
             threads_read=live.get("threads"))
    # Dec 4 2026: count stalled handoffs live from the held folders and resolutions. The old source was a launchd stdout log line, which is
    # only as fresh as its last run (it still said 2 after both handoffs were closed). The log is the fallback only.
    try:
        from stage_linkedin_instinct_replies import stalled_handoffs
        li["stalled_handoffs"] = len(stalled_handoffs(queue, now=now))
    except Exception:
        try:
            last = ""
            for ln in (queue / "linkedin-reply-sla.stdout.log").read_text(encoding="utf-8", errors="replace").splitlines():
                if ln.startswith("linkedin-sla"):
                    last = ln
            m = re.search(r"stalled_handoffs=(\d+)", last)
            li["stalled_handoffs"] = int(m.group(1)) if m else 0
        except OSError:
            li["stalled_handoffs"] = 0
    try:
        from comms_coverage import linkedin_handling_gap, LI_UNHANDLED_WARN_H
        gap = [g for g in linkedin_handling_gap(queue, now) if g["waiting_hours"] >= LI_UNHANDLED_WARN_H]
        li["unhandled_over_4h"] = len(gap)
        if gap:
            li["handling_gap"] = True
    except Exception:  # noqa: BLE001
        pass
    chans.append(li)

    # ---- Gmail (Mini SLA ledger and snapshot; platform connector record adds the live read)
    plat = _platform(queue, "gmail", now_ts)
    sla_ts = _mtime(queue / "email-reply-sla.stdout.log")
    snap = _jload(queue / "funnels" / "inputs" / "gmail_threads_detail.json") or {}
    snap_ts = _parse_et(snap.get("as_of") or "")
    plat_ts = _parse_et(plat.get("checked_at_et", "")) if plat else None
    # Freshness of the DATA, not of the job: a ledger pass over a 90 minute old snapshot is a 90 minute old answer.
    cands = [t for t in (plat_ts, snap_ts) if t]
    items = []
    try:
        with open(queue / "email-reply-sla.tsv", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                # inbound waits only: an empty last_from_them is a quiet thread where THEY owe us (not a reply owed by Rodney)
                if r.get("status") in ("waiting", "escalated", "held-for-Rodney") and (r.get("last_from_them") or "").strip():
                    try:
                        w = float(r.get("waiting_hours") or 0)
                    except ValueError:
                        w = 0.0
                    cat = goal_tag("%s %s %s" % (r.get("company", ""), r.get("subject", ""), r.get("person", "")), pats, r.get("kind", ""))
                    items.append({"who": r.get("person", ""), "category": cat, "wait_h": w})
    except OSError:
        pass
    af = _jload(queue / "dispatch" / "advance-first.json") or {}
    newest_by_sender: dict = {}
    for t in snap.get("threads") or []:
        for s in t.get("senders") or []:
            em = s.get("email", "")
            d = mail_date(t.get("date") or "")
            if d:
                nm = (s.get("name") or "").strip().lower()
                for key in (em, nm, nm.split(" ")[0] if nm and nm not in ("me", "noreply") else ""):
                    if key:
                        newest_by_sender[key] = max(newest_by_sender.get(key, 0), d.timestamp())
    superseded: list = []
    marks = handled_marks(queue)
    marked_handled: list = []
    for a in af.get("awaiting_action") or []:
        if a.get("tier") != 0:
            continue
        d = mail_date(a.get("date") or "")
        if not d or now_ts - d.timestamp() > 7 * 86400:
            continue
        if a.get("thread_id") in marks and marks[a["thread_id"]][0] >= d.timestamp():
            marked_handled.append(a.get("from", ""))
            continue
        if any(newest_by_sender.get(e, 0) > d.timestamp() + 60 for e in [a.get("email", ""), (a.get("from") or "").strip().lower(), (a.get("from") or "").strip().lower().split(" ")[0]] if e):
            superseded.append(a.get("from", ""))
            continue   # a newer message from the same sender exists: treat as superseded, not waiting
        items.append({"who": a.get("from", ""), "category": goal_tag(a.get("subject", ""), pats) or "jobs_recruiters",
                      "wait_h": round((now_ts - d.timestamp()) / 3600, 1), "source": "advance-first (snapshot; handled state unverified)"})
    items += [i for i in (plat.get("threads") or []) if not plat.get("stale_record")]
    gm = _ch("gmail", watcher="Mini launchd email-reply-sla (2 h) + Gmail snapshot; platform routines 'Gmail incoming reply pilot' and 'Outreach reply watch' record via platform_check_record.py",
             last_check_ts=max(cands) if cands else None, waiting=len(items), oldest_wait_h=max([i["wait_h"] for i in items] or [0.0]),
             goal_threads=_goal_sorted([i for i in items if i.get("category")]), evidence="email-reply-sla.tsv, funnels/inputs/gmail_threads_detail.json, state/platform-checks/gmail.json",
             platform_checked_at=plat.get("checked_at_et", ""), snapshot_as_of=snap.get("as_of", ""), superseded_not_counted=superseded, marked_no_reply_needed=marked_handled)
    chans.append(gm)

    # ---- Slack, X DMs, Calendly: platform-checked only
    for cid, watcher in (("slack", "Grok Bot Slack control-panel routine (platform) plus Mini outbound watchers; inbound DMs and mentions recorded via platform_check_record.py"),
                         ("x_dms", "X connector read by the platform routine (conversation list and request counts only, requests never opened)"),
                         ("calendly", "Calendly bookings API read by the platform routine; bookings also arrive as Gmail and Calendar events")):
        rec = _platform(queue, cid, now_ts)
        ts = _parse_et(rec.get("checked_at_et", "")) if rec else None
        items = rec.get("threads") or []
        items = [dict(i, category=i.get("category") or goal_tag(i.get("who", "") + " " + i.get("gist", ""), pats)) for i in items]
        ch = _ch(cid, watcher=watcher, last_check_ts=ts, waiting=int(rec.get("waiting", len(items)) or 0),
                 oldest_wait_h=float(rec.get("oldest_wait_h", 0) or 0), goal_threads=_goal_sorted([i for i in items if i.get("category")]),
                 evidence="state/platform-checks/%s.json" % cid, platform_checked_at=rec.get("checked_at_et", ""),
                 note=rec.get("note", ""), pending_requests_unopened=rec.get("pending_requests_unopened"))
        if not rec:
            ch["no_watcher"] = True
            ch["note"] = "no platform record has ever been written"
        chans.append(ch)

    # ---- iMessage: counts and ages only
    if imsg is None:
        try:
            import imsg_metadata
            imsg = imsg_metadata.read(now_ts)
            if not imsg.get("readable"):
                # launchd python has no Full Disk Access; accept counts written by an FDA context within 2x the interval
                imsg = imsg_metadata.read_cache(queue, 2 * CHANNELS["imessage"][1] * 60, now_ts) or imsg
        except Exception as exc:  # noqa: BLE001
            imsg = {"readable": False, "error": type(exc).__name__}
    cls = (imsg or {}).get("classes") or {}
    person = cls.get("person") or {}
    im = _ch("imessage", watcher="comms_scorecard reads chat.db metadata every 15 min: counts and ages by thread class, no text, no handle. Real-person texts are NOT read by any agent by design",
             last_check_ts=now_ts if (imsg or {}).get("readable") else None, waiting=int(person.get("awaiting_reply", 0)),
             oldest_wait_h=float(person.get("oldest_wait_h", 0) or 0), goal_threads=[], content_unread_by_design=True,
             evidence="Messages chat.db metadata via tools/imsg_metadata.py",
             agent_threads_awaiting={k: (cls.get(k) or {}).get("awaiting_reply", 0) for k in ("instinct", "dots")},
             other_classes={k: (cls.get(k) or {}).get("awaiting_reply", 0) for k in ("short_code", "group", "other")})
    if (imsg or {}).get("from_cache"):
        im["last_check_ts"] = float(imsg.get("written_epoch", 0)) or None
        im["note"] = "counts from a cache written by an FDA context"
    if not (imsg or {}).get("readable"):
        im["note"] = "chat.db not readable from this process: grant Full Disk Access to /usr/bin/python3 (needs Rodney) or run imsg_metadata.py --write from an FDA context every 15 min"
    chans.append(im)

    # ---- Calendar invites
    busy = _jload(queue / "state" / "calendar-busy.json") or {}
    ts = _parse_et(busy.get("fetched_at") or "")
    rec = _platform(queue, "calendar_invites", now_ts)
    cal = _ch("calendar_invites", watcher="launchd calendar-refresh (5 min snapshot) + meetingguard (2 min); invite attendee and RSVP audit recorded by the platform check",
              last_check_ts=ts, waiting=int(rec.get("waiting", 0) or 0), oldest_wait_h=float(rec.get("oldest_wait_h", 0) or 0),
              goal_threads=[], evidence="state/calendar-busy.json + state/platform-checks/calendar_invites.json", note=rec.get("note", ""))
    chans.append(cal)

    # ---- 313 number
    chans.append(_ch("number_313", watcher="none yet", no_watcher=True, last_check_ts=None,
                     note="Red until COS-291 buys the number. Plan: Twilio inbound webhook to a Vercel function that appends to a private store; the Mini pulls outbound (no inbound port), writes the thread into this scorecard."))

    for c in chans:
        _rag(c, CHANNELS[c["id"]][1], now_ts)
        c["evidence_kind"] = EVIDENCE_KIND[c["id"]]
        c["last_check_et"] = _et(c.pop("last_check_ts", None))
        c["goal_waiting"] = len(c["goal_threads"])
    reds = [c["id"] for c in chans if c["rag"] == "red"]
    green_n = sum(1 for c in chans if c["rag"] == "green")
    goal_total = sum(c["goal_waiting"] for c in chans)
    return {"generated_at_et": now.strftime("%Y-%m-%d %H:%M ET"), "generated_epoch": int(now_ts),
            "summary": {"channels": len(chans), "green": green_n, "amber": sum(1 for c in chans if c["rag"] == "amber"), "red": len(reds),
                        "percent_green": round(100.0 * green_n / len(chans)), "goal_threads_waiting": goal_total,
                        "goal_threads_over_12h": sum(c["goal_over_12h"] for c in chans), "red_channels": reds},
            "channels": chans, "rules": "red: watcher stale over 2x interval, goal thread over 12 h, or no watcher"}


def public_view(sc: dict) -> dict:
    """Sanitized for the phone dashboard: channel names, status, counts, ages. No sender names or subjects."""
    return {"generated_at": sc["generated_at_et"], "summary": sc["summary"],
            "channels": [{"channel": c["channel"], "rag": c["rag"], "last_check": c["last_check_et"], "waiting": c["waiting"],
                          "oldest_wait_h": round(c["oldest_wait_h"], 1), "goal_waiting": c["goal_waiting"], "why": "; ".join(c["reasons"])[:140]}
                         for c in sc["channels"]]}


def write_atomic(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".new.%d" % os.getpid())
    tmp.write_text(json.dumps(obj, indent=1, default=str) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def newly_red(prev: dict | None, sc: dict) -> list[dict]:
    """Channels red now that were not red in the previous scorecard (the only trigger for a Slack post)."""
    was = {c["id"]: c["rag"] for c in (prev or {}).get("channels", [])}
    return [c for c in sc["channels"] if c["rag"] == "red" and was.get(c["id"]) != "red"]


def goal_ledger(queue: Path, sc: dict, now: dt.datetime, dry_run: bool) -> dict:
    """Per day: every goal thread ever seen waiting, and whether it has since left the waiting list (answered or superseded).
    answered = seen waiting earlier today and absent now. Feeds the 9 PM Pre-Night line."""
    p = queue / "state" / "comms_goal_ledger.json"
    day = now.strftime("%Y-%m-%d")
    led = _jload(p) or {}
    if led.get("day") != day:
        led = {"day": day, "threads": {}}
    cur = {}
    for c in sc["channels"]:
        for g in c["goal_threads"]:
            cur["%s|%s|%s" % (c["id"], g["who"], g["category"])] = g
    for k, g in cur.items():
        rec = led["threads"].setdefault(k, {"first_seen_et": now.strftime("%H:%M"), "who": g["who"], "category": g["category"]})
        rec.pop("answered_at_et", None)
    for k, rec in led["threads"].items():
        if k not in cur and "answered_at_et" not in rec:
            rec["answered_at_et"] = now.strftime("%H:%M")
    answered = sum(1 for r in led["threads"].values() if "answered_at_et" in r)
    led["summary"] = {"waiting": len(cur), "answered_today": answered, "seen_today": len(led["threads"])}
    if not dry_run:
        write_atomic(p, led)
    return led["summary"]


def run(queue: Path, dry_run: bool = False, now: dt.datetime | None = None, imsg: dict | None = None) -> dict:
    queue = Path(queue)
    prev = _jload(queue / "state" / "comms_scorecard.json")
    sc = build(queue, now, imsg)
    sc["newly_red"] = [c["id"] for c in newly_red(prev, sc)]
    sc["goal_threads_today"] = goal_ledger(queue, sc, now or dt.datetime.now(ET), dry_run)
    if not dry_run:
        write_atomic(queue / "state" / "comms_scorecard.json", sc)
        write_atomic(queue / "state" / "comms_scorecard_public.json", public_view(sc))
        hist = queue / "state" / "comms_scorecard_history.tsv"
        with open(hist, "a", encoding="utf-8") as fh:
            s = sc["summary"]
            fh.write("%s\t%d\t%d\t%d\t%d\t%d\n" % (sc["generated_at_et"], s["green"], s["amber"], s["red"], s["goal_threads_waiting"], s["goal_threads_over_12h"]))
    return sc


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    out = run(Path(a.queue), dry_run=a.dry_run)
    for c in out["channels"]:
        print("%-6s %-18s waiting=%-3d oldest=%-5.1fh goal=%d last=%s %s" % (c["rag"].upper(), c["channel"], c["waiting"], c["oldest_wait_h"], c["goal_waiting"], c["last_check_et"], "; ".join(c["reasons"])))
    print(json.dumps(out["summary"]))
