#!/usr/bin/env python3
"""COS-270 (Dec 3 2026): headless LinkedIn inbox reader that cannot silently die.

Root cause it fixes: LinkedIn reads only happened inside the screen-lane opportunity sweep, which
yields the moment Rodney touches the Mini (HID idle < 0.75 s), is booted out during meeting pauses,
and loses its browser when Chrome is force-quit. The SLA job then only wrote a heartbeat/flag that
nobody acted on, and draft-for-Rodney threads sat in held/ waiting on an Instinct DONE that could
never arrive.

This reader:
  * runs tools/linkedin_inbox_read.mjs in the headless agent-parallel profile (no screen lane, no yield);
  * ENUMERATES threads and writes the unanswered list (last message from the other person), not just a
    heartbeat: state/linkedin-inbox-live.json and state/linkedin-unanswered.tsv;
  * records the inbox-checked heartbeat ONLY when the inbox was really enumerated while signed in;
  * on auth wall / read failure: restarts the agent-parallel profile once and retries, then raises a
    real alert (raise_alert.py: flag + ESCALATIONS.md + Rodney self-iMessage with cooldown/quiet hours);
  * raises LINKEDIN-UNANSWERED when any thread has waited longer than UNANSWERED_ALERT_HOURS;
  * honors explicit pauses (PAUSE, MEETING_PAUSE.flag, MANUAL_PAUSE.flag) by skipping, and the
    LaunchAgent has RunAtLoad so a resume triggers an immediate read.
READ ONLY. Never sends a LinkedIn message.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE_DEFAULT = Path(os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
TOOLS = Path(__file__).resolve().parent
NODE = os.environ.get("NODE_BIN", "/opt/homebrew/bin/node")
SELF_NAMES = {"rodney Owner", "rodney Owner jr", "rodney Owner jr.", "you"}
UNANSWERED_ALERT_HOURS = 12.0
PAUSE_FILES = ("PAUSE", "MEETING_PAUSE.flag", "MANUAL_PAUSE.flag")
LIVE_JSON = "state/linkedin-inbox-live.json"
UNANSWERED_TSV = "state/linkedin-unanswered.tsv"
READER_LOG = "state/linkedin-inbox-reader.log"
BASELINE_JSON = "state/linkedin-inbox-baseline.json"
PARTIAL_FRACTION = 0.5   # a read with under half the usual thread count is a truncated render, not an empty inbox
PARTIAL_MIN_BASELINE = 20
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def now_et(now=None) -> dt.datetime:
    return (now or dt.datetime.now(ET)).astimezone(ET)


def paused(queue: Path) -> str:
    for name in PAUSE_FILES:
        if (queue / name).exists():
            return name
    return ""


def list_time_to_dt(label: str, now: dt.datetime) -> dt.datetime | None:
    """LinkedIn list stamps: '9:18 PM' (today), 'Tue' (this week), 'Dec 2', 'Nov 28, 2025'."""
    s = (label or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*([AP]M)", s, re.I)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "PM" else 0)
        return now.replace(hour=h, minute=int(m.group(2)), second=0, microsecond=0)
    low = s.lower()[:3]
    if low in WEEKDAYS and len(s) <= 9:
        back = (now.weekday() - WEEKDAYS.index(low)) % 7 or 7
        return (now - dt.timedelta(days=back)).replace(hour=12, minute=0, second=0, microsecond=0)
    m = re.fullmatch(r"([A-Za-z]{3})\w*\s+(\d{1,2})(?:,\s*(\d{4}))?", s)
    if m and m.group(1).lower() in MONTHS:
        year = int(m.group(3)) if m.group(3) else now.year
        d = dt.datetime(year, MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)), 12, 0, tzinfo=ET)
        if d > now + dt.timedelta(days=1):
            d = d.replace(year=year - 1)
        return d
    return None


DELETED_RE = re.compile(r"^\s*this message has been deleted\.?\s*$", re.I)


def _first_name(name: str) -> str:
    return re.sub(r"[^\w'-]", "", (re.split(r"[\s,]+", (name or "").strip()) or [""])[0])


def preview_ambiguous(thread: dict) -> bool:
    """COS-270 fp fix: the list preview only proves the sender when it starts with 'You:' or '<FirstName>:'.
    InMail previews show the subject line, and deleted-message previews hide who spoke last."""
    snip = (thread.get("snippet") or "").strip()
    if not snip or DELETED_RE.match(snip):
        return True
    if snip.startswith("You:"):
        return False
    first = _first_name(thread.get("name") or "")
    return not (first and snip.startswith(first))


def last_real_message(msgs: list[dict]) -> dict | None:
    """Latest message that was not deleted. Deleted messages (either side) do not count as speaking last."""
    for m in reversed(msgs or []):
        if not DELETED_RE.match(m.get("text") or ""):
            return m
    return None


def is_unanswered(thread: dict) -> bool | None:
    """True when the other person spoke last, False when Rodney did, None when unknown.
    The opened thread's real message list always wins over the list preview."""
    if thread.get("sys"):
        return False
    msgs = thread.get("msgs") or []
    if msgs:
        last = last_real_message(msgs)
        if last is None:
            return False
        sender = (last.get("sender") or "").strip().lower()
        if sender:
            return sender not in SELF_NAMES
    if thread.get("mine"):
        return False
    if preview_ambiguous(thread):
        return None  # unknown: never count an unopened ambiguous preview as unanswered
    return True


# COS-270 closers: "thanks / you're welcome / have a great weekend / I'll keep an eye out / I'll send it later"
# with no question or ask are no-reply-needed. Anything with a question, ask, scheduling or a concrete
# opportunity stays reply-needed, and anything unrecognized stays reply-needed (err toward replying).
ASK_RE = re.compile(
    r"\?|\b(could|can|would|will) you\b|\bplease\b|\blet me know\b|\bare you\b|\bdo you\b|\bsend (me|over)\b"
    r"|\bshare (your|a)\b|\b(call|meet|meeting|chat|zoom|schedule|calendar|available|availability|interview)\b"
    r"|\b(tomorrow|today|tonight|weekend|morning|afternoon|evening|next week|this week|works for you|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|\b\d{1,2}(:\d{2})?\s*(am|pm)\b"
    r"|\b(resume|job description|jd|salary|rate|position|role)\b|\binterested\b|\bnumber\b|\bemail\b",
    re.I)
CLOSER_RE = re.compile(
    r"\b(thanks|thank you|thx|ty|appreciate|you'?re (very )?welcome|my pleasure|no problem|sounds (good|great)|perfect|awesome"
    r"|have a (great|good|nice|wonderful)|happy (holidays|thanksgiving|new year)|enjoy|take care|cheers|congrats"
    r"|(i'?ll|i will|will) (keep an eye out|keep you posted|share|send|get (that|it) over|circle back|reach out)"
    r"|keep an eye out|always more out there|lots? of great opportunities|great opportunities (right now|out there))\b",
    re.I)
NO_REPLY_TSV = "state/linkedin-no-reply-needed.tsv"
CLOSERS_TSV = "state/linkedin-closers.tsv"


def _strip_sender(text: str, name: str = "") -> str:
    t = (text or "").strip()
    first = _first_name(name)
    if first and t.startswith(first):
        t = re.sub(r"^[^:]{1,40}:\s*", "", t, count=1)
    return t


def classify_reply_needed(text: str, name: str = "") -> tuple[bool, str]:
    """(reply_needed, reason). Closer only when it has a closer phrase AND no question/ask/scheduling/opportunity."""
    t = _strip_sender(text, name)
    if not t:
        return True, "empty-unknown"
    # well-wishes like "have a great weekend" mention a day but are not scheduling
    t_ask = re.sub(r"\b(have|enjoy|hope you have) an? (great|good|nice|wonderful|relaxing) (weekend|day|week|holiday|thanksgiving)s?\b", "", t, flags=re.I)
    if ASK_RE.search(t_ask):
        return True, "question-or-ask"
    if CLOSER_RE.search(t) and len(t) <= 280:
        return False, "closer"
    return True, "unrecognized"


def load_no_reply_overrides(queue: Path | None) -> list[dict]:
    """Manual no-reply-needed marks: name + gist prefix. A newer message changes the gist, so the mark expires."""
    if queue is None:
        return []
    path = Path(queue) / NO_REPLY_TSV
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0] and parts[1]:
            out.append({"name": parts[0], "gist_prefix": parts[1]})
    return out


def unanswered_rows(threads: list[dict], now: dt.datetime, queue: Path | None = None,
                    include_closers: bool = False) -> list[dict]:
    """Reply-needed rows (default). include_closers=True returns every unanswered row with reply_needed set."""
    overrides = load_no_reply_overrides(queue)
    rows = []
    for row in _all_unanswered(threads, now):
        needed, reason = classify_reply_needed(row["gist"], row["name"])
        clean = _strip_sender(row["gist"], row["name"])
        if needed and any(o["name"] == row["name"] and clean.startswith(o["gist_prefix"]) for o in overrides):
            needed, reason = False, "marked-no-reply-needed"
        row.update(gist=clean, reply_needed=needed, reply_reason=reason)
        if needed or include_closers:
            rows.append(row)
    return rows


def _all_unanswered(threads: list[dict], now: dt.datetime) -> list[dict]:
    rows = []
    for t in threads:
        if is_unanswered(t) is not True:
            continue
        last = list_time_to_dt(t.get("time") or "", now)
        msgs = t.get("msgs") or []
        lr = last_real_message(msgs) if msgs else None
        text = (lr.get("text") if lr else t.get("snippet")) or ""
        rows.append({
            "name": t.get("name") or "",
            "headline": t.get("headline") or "",
            "last_from_them": t.get("time") or "",
            "waiting_hours": "" if last is None else f"{max(0.0, (now - last).total_seconds() / 3600):.1f}",
            "gist": re.sub(r"\s+", " ", text)[:200],
            "thread_url": t.get("thread_url") or "",
        })
    return rows


def load_baseline(queue: Path) -> int:
    try:
        return int(json.loads((Path(queue) / BASELINE_JSON).read_text(encoding="utf-8")).get("good_threads") or 0)
    except Exception:  # noqa: BLE001
        return 0


def save_baseline(queue: Path, n: int, now: dt.datetime) -> None:
    p = Path(queue) / BASELINE_JSON
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"good_threads": n, "at_et": now.strftime("%Y-%m-%d %H:%M ET")}), encoding="utf-8")


def is_partial_read(n_threads: int, baseline: int) -> bool:
    """Dec 4 2026: under load the lazy conversation list rendered 4-7 of 40 threads and the reader recorded that as
    a clean read, overwrote the unanswered list (9 -> 3) and refreshed the heartbeat. Only a baseline established by
    an earlier full read can call a short read partial, so a genuinely small inbox is never flagged."""
    return baseline >= PARTIAL_MIN_BASELINE and n_threads < max(10, int(baseline * PARTIAL_FRACTION))


def carry_forward_unanswered(queue: Path, current_rows: list[dict], now: dt.datetime) -> list[dict]:
    """Keep previously seen unanswered threads that a truncated read could not see, flagged and re-aged."""
    try:
        prev = json.loads((Path(queue) / LIVE_JSON).read_text(encoding="utf-8")).get("unanswered") or []
    except Exception:  # noqa: BLE001
        return current_rows
    seen = {r.get("thread_url") for r in current_rows if r.get("thread_url")}
    out = list(current_rows)
    for r in prev:
        if r.get("thread_url") and r["thread_url"] in seen:
            continue
        r = dict(r, carried_from_previous_read=True)
        t = list_time_to_dt(r.get("last_from_them") or "", now)
        if t is not None:
            r["waiting_hours"] = f"{max(0.0, (now - t).total_seconds() / 3600):.1f}"
        out.append(r)
    return out


def run_node(max_threads: int, open_threads: int, timeout: int) -> dict:
    cmd = [NODE, str(TOOLS / "linkedin_inbox_read.mjs"), "--max", str(max_threads), "--open", str(open_threads)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout-{timeout}s", "threads": []}
    for line in reversed((out.stdout or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                break
    return {"ok": False, "error": ("no-json: " + (out.stderr or "")[-200:]).strip(), "threads": []}


def restart_profile() -> str:
    """Self-heal: (re)start the headless agent-parallel profile. Never kills Rodney's Chrome or Zoom."""
    script = QUEUE_DEFAULT / "profiles" / "agent-parallel.sh"
    if not script.exists():
        return "no-script"
    try:
        r = subprocess.run(["/bin/bash", str(script), "headless"], capture_output=True, text=True, timeout=90)
        return f"rc={r.returncode}"
    except Exception as exc:  # noqa: BLE001
        return type(exc).__name__


def alert(queue: Path, kind: str, reason: str, send_imsg: bool) -> None:
    try:
        sys.path.insert(0, str(TOOLS))
        import raise_alert
        raise_alert.raise_alert(queue, kind, reason, send_imsg=send_imsg)
    except Exception as exc:  # noqa: BLE001
        (queue / f"ALERT-{kind}.txt").write_text(f"{reason}\n(raise_alert failed: {exc})\n")
        (queue / f"ALERT-{kind}.flag").write_text(reason + "\n")


def clear(queue: Path, kind: str) -> None:
    try:
        sys.path.insert(0, str(TOOLS))
        import raise_alert
        raise_alert.clear_alert(queue, kind)
    except Exception:  # noqa: BLE001
        pass


def log(queue: Path, line: str) -> None:
    p = queue / READER_LOG
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(line.rstrip() + "\n")


def write_outputs(queue: Path, result: dict, rows: list[dict], now: dt.datetime) -> None:
    (queue / "state").mkdir(parents=True, exist_ok=True)
    live = dict(result, read_at_et=now.strftime("%Y-%m-%d %H:%M ET"), unanswered=rows)
    tmp = queue / (LIVE_JSON + ".tmp")
    tmp.write_text(json.dumps(live, indent=1), encoding="utf-8")
    tmp.replace(queue / LIVE_JSON)
    cols = ["name", "headline", "last_from_them", "waiting_hours", "gist", "thread_url"]
    body = "\t".join(cols) + "\n" + "".join(
        "\t".join(str(r.get(c, "")).replace("\t", " ") for c in cols) + "\n" for r in rows)
    tmp = queue / (UNANSWERED_TSV + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(queue / UNANSWERED_TSV)


def read_inbox(queue: Path, *, now=None, send_imsg: bool = True, runner=run_node, healer=restart_profile,
               max_threads: int = 40, open_threads: int = 15, timeout: int = 600, force: bool = False,
               settle=lambda: time.sleep(20)) -> dict:
    queue = Path(queue)
    now = now_et(now)
    stamp = now.strftime("%Y-%m-%d %H:%M ET")
    p = paused(queue)
    if p and not force:
        log(queue, f"{stamp}\tskipped\tpaused={p}")
        return {"status": "skipped-paused", "pause": p}
    result = runner(max_threads, open_threads, timeout)
    healed = ""
    if not (result.get("ok") and result.get("signed_in")):
        healed = healer()
        result = runner(max_threads, open_threads, timeout)
    if not (result.get("ok") and result.get("signed_in")):
        err = result.get("error") or "unknown"
        kind = "LINKEDIN-AUTH" if err == "auth-wall" else "LINKEDIN-READ-FAILED"
        reason = (f"{stamp} LinkedIn inbox read failed ({err}) after a profile restart ({healed}). "
                  "Headless agent-parallel profile may be signed out of LinkedIn; it needs a re-sign-in.")
        alert(queue, kind, reason, send_imsg)
        log(queue, f"{stamp}\tfailed\t{err}\thealed={healed}")
        return {"status": "failed", "error": err, "healed": healed}
    threads = result.get("threads") or []
    baseline = load_baseline(queue)
    partial = False
    if is_partial_read(len(threads), baseline):
        settle()
        again = runner(max_threads, open_threads, timeout)
        if again.get("ok") and again.get("signed_in") and len(again.get("threads") or []) > len(threads):
            result, threads = again, again.get("threads") or []
        partial = is_partial_read(len(threads), baseline)
    every = unanswered_rows(threads, now, queue=queue, include_closers=True)
    rows = [x for x in every if x.get("reply_needed")]
    closers = [x for x in every if not x.get("reply_needed")]
    if partial:
        # Truncated render: keep what we saw plus every previously known unanswered thread, do NOT refresh the
        # heartbeat (a short read proves nothing about the rest of the inbox), and say so loudly in the log.
        rows = carry_forward_unanswered(queue, rows, now)
        write_outputs(queue, dict(result, closers=closers, partial=True, baseline_threads=baseline), rows, now)
        log(queue, f"{stamp}\tpartial\tthreads={len(threads)}\tbaseline={baseline}\tunanswered={len(rows)}\tcarried="
                   f"{sum(1 for r in rows if r.get('carried_from_previous_read'))}\thealed={healed or '-'}")
        recent = [l for l in (queue / READER_LOG).read_text(encoding="utf-8").splitlines()[-3:]]
        if len(recent) == 3 and all("\tpartial\t" in l for l in recent):
            alert(queue, "LINKEDIN-READ-FAILED",
                  f"{stamp} LinkedIn inbox reads were truncated 3 times in a row ({len(threads)} of ~{baseline} threads). "
                  "Heartbeat not refreshed; list kept from the last full read.", send_imsg)
        return {"status": "partial", "threads": len(threads), "baseline": baseline, "unanswered": rows, "healed": healed}
    save_baseline(queue, len(threads), now)
    write_outputs(queue, dict(result, closers=closers), rows, now)
    cols = ["name", "last_from_them", "reply_reason", "gist", "thread_url"]
    (queue / CLOSERS_TSV).write_text("\t".join(cols) + "\n" + "".join(
        "\t".join(str(c.get(k, "")).replace("\t", " ") for k in cols) + "\n" for c in closers), encoding="utf-8")
    from linkedin_reply_sla import record_linkedin_inbox_read
    hb = record_linkedin_inbox_read(queue, when=now, task="linkedin-inbox-reader", source="LinkedIn Messaging")
    clear(queue, "LINKEDIN-AUTH")
    clear(queue, "LINKEDIN-READ-FAILED")
    old = [r for r in rows if r["waiting_hours"] and float(r["waiting_hours"]) >= UNANSWERED_ALERT_HOURS]
    if old:
        names = ", ".join(f"{r['name']} ({r['last_from_them']})" for r in old[:12])
        alert(queue, "LINKEDIN-UNANSWERED",
              f"{stamp} {len(old)} LinkedIn threads waiting on Rodney's reply over {UNANSWERED_ALERT_HOURS:.0f} h: {names}. "
              f"List: {UNANSWERED_TSV}", send_imsg)
    else:
        clear(queue, "LINKEDIN-UNANSWERED")
    log(queue, f"{stamp}\tok\tthreads={len(threads)}\tunanswered={len(rows)}\tclosers={len(closers)}\tover_{UNANSWERED_ALERT_HOURS:.0f}h={len(old)}\thealed={healed or '-'}")
    return {"status": "ok", "threads": len(threads), "unanswered": rows, "closers": closers, "heartbeat": hb, "healed": healed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--no-imsg", action="store_true")
    ap.add_argument("--force", action="store_true", help="read even if a pause flag exists")
    ap.add_argument("--max", type=int, default=40)
    ap.add_argument("--open", type=int, default=15)
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(TOOLS))
    res = read_inbox(Path(a.queue), send_imsg=not a.no_imsg, max_threads=a.max, open_threads=a.open,
                     timeout=a.timeout, force=a.force)
    print(json.dumps({k: v for k, v in res.items() if k != "heartbeat"}, default=str)[:4000])
    return 0 if res["status"] in {"ok", "skipped-paused", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
