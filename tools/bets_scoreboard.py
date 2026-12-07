#!/usr/bin/env python3
"""Job-search bet scoreboard (Rodney, Dec 4 2026 8:07 PM ET, relayed by Jobs/Chief of Staff).

Bet: 40+ tailored, ATS-receipted applications a week to US-remote $170K+ roles, a warm intro attempt
on every top-20 target, and 5 interviews by Dec 18 2026.

Writes one entry per day to state/bets_scoreboard.json and one read-back line to events.log.
Scripts only, no model. Read-only on Gmail (tools/gmail_read.py, narrow query) and calendar
(state/upcoming-meetings.json + MEETINGS.tsv, cancellations from state/meeting_cancellations.json).

Counting rules (honest, never inflated):
  apps_sent_receipted  Classified Gmail confirmation emails in state/apply-receipts-ledger.tsv,
                       using the shared classifier in apply_receipt_reconcile.py (same path
                       as the daily results report). Security-code, verification, rejection,
                       and ATS-domain placeholder rows are excluded. "today" is the daily
                       results window (last 8:15 PM ET through the next 8:15 PM). Week is
                       Monday 00:00 ET through the window end. Deduped by Gmail id.
  intros_attempted     sent-ledger.tsv rows for the top-20 intro ticket (sends need Rodney's OK).
  replies              Gmail recruiter/hiring replies this week from companies Rodney applied to
                       (not receipts, not rejections), unique threads.
  interviews_scheduled interview/screen events on the calendar or MEETINGS.tsv, not canceled.
    python3 tools/bets_scoreboard.py [--queue Q] [--no-gmail] [--dry-run]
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
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
QUEUE = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
OUT_REL = "state/bets_scoreboard.json"
SHEET_SNAPSHOT_REL = "state/jobs-sheet-scoreboard.csv"
BET_ID = "jobs-40-a-week-20261204"
BET_START = dt.date(2026, 12, 4)
GOAL_DATE = dt.date(2026, 12, 18)
WEEKLY_TARGET = 40
INTERVIEW_TARGET = 5
DAILY_LANE_TARGET = 8
INTRO_TICKET_FILE = "state/top20-intros-ticket-id"
HANDOFF_COHORT_CUTOFF = "2026-12-04 20:07"
INTERVIEW_RX = re.compile(r"\b(interview|phone screen|technical screen|recruiter (call|screen)|hiring manager|onsite|"
                          r"tech screen|screening call)\b", re.I)
REPLY_RX = re.compile(r"next steps|schedule (a|some) (call|time)|your availability|phone screen|\binterview\b|"
                      r"would love to (chat|connect|speak)|speak with you|set up a (call|time)|move forward with your",
                      re.I)
AUTO_RX = re.compile(r"reminder|out of office|invitation from|invitation:|updated invitation|thank(s| you) for your "
                     r"(interest|patience)|confirmation$|^accepted:|^declined:|pr run failed|newsletter", re.I)
PLATFORM_DOMAINS = ("github.com", "google.com", "calendar.google.com", "greenhouse-mail.io", "greenhouse.io",
                    "ashbyhq.com", "lever.co", "myworkday.com", "rippling.com", "linkedin.com", "zoom.us",
                    "calendly.com", "gmail.com", "workablemail.com", "smartrecruiters.com")
HANDOFF_WINDOW = (dt.date(2026, 12, 2), dt.date(2026, 12, 4))


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def _tsv(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", errors="replace", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _day(s: str):
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def week_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())


GMAIL_ID_RX = re.compile(r"(?i)\b(?:gmail\s+)?([0-9a-f]{16})\b")
DUP_NOTE_RX = re.compile(
    r"(?i)(?:receipt-only\s+)?duplicate of row\s+\d+"
    r"|same evidence record as"
    r"|not counted as a separate application"
    r"|exact duplicate"
)


def _is_application_flag(val: str) -> bool:
    return (val or "").strip().lower() in {"true", "yes"}


def _gmail_id(text: str) -> str:
    m = GMAIL_ID_RX.search(text or "")
    return (m.group(1).lower() if m else "")


def _is_duplicate_row(notes: str) -> bool:
    """True when this row itself is a duplicate of another row, not a canonical
    application that later recorded a resubmission on the same row."""
    return bool(DUP_NOTE_RX.search(notes or ""))


def _parse_applied_date(val) -> dt.date | None:
    s = str(val or "").strip()
    if not s:
        return None
    d = _day(s)
    if d:
        return d
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})$", s)
    if m:
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000
        try:
            return dt.date(year, month, day)
        except ValueError:
            return None
    try:
        n = float(s)
    except ValueError:
        return None
    if 20000 < n < 80000:
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(n))
    return None


def _sheet_field(row: dict, *names: str) -> str:
    keys = {k.lower(): k for k in (row or {})}
    for name in names:
        k = keys.get(name.lower())
        if k is not None:
            return str(row.get(k) or "")
    return ""


def _role_key(company: str, role: str) -> str:
    import apply_receipt_reconcile as arr
    return f"{arr._norm_name(company)}|{arr._norm_name(role)}"


def load_jobs_sheet_for_count(queue: Path) -> tuple[list[dict], str]:
    """Prefer the Notes-inclusive snapshot; fall back to the newest live export."""
    import apply_receipt_reconcile as arr
    snap = Path(queue) / SHEET_SNAPSHOT_REL
    fresh = arr.newest_sheet_csv(queue)
    path = None
    if snap.is_file() and (not fresh or snap.stat().st_mtime_ns >= fresh.stat().st_mtime_ns):
        path = snap
    elif fresh:
        path = fresh
    if not path:
        return [], "Jobs Sheet snapshot missing (no CSV)"
    rows = arr.load_sheet_rows(path)
    rel = str(path)
    try:
        rel = str(Path(path).resolve().relative_to(Path(queue).resolve()))
    except ValueError:
        rel = str(path)
    return rows, rel


def iter_receipted_sheet_rows(sheet_rows: list[dict]) -> list[dict]:
    """Real applications with a Gmail confirmation, deduped, duplicates excluded."""
    items = []
    seen_gmail = set()
    seen_role = set()
    for idx, row in enumerate(sheet_rows, start=2):
        raw_no = _sheet_field(row, "row", "Row", "sheet_row")
        try:
            sheet_row = int(str(raw_no).strip()) if str(raw_no).strip() else idx
        except ValueError:
            sheet_row = idx
        applied = _parse_applied_date(_sheet_field(row, "Applied date", "applied_date"))
        flag = _sheet_field(row, "Is application", "is_application")
        conf = _sheet_field(row, "Confirmation", "confirmation")
        notes = _sheet_field(row, "Notes", "notes")
        gid = _gmail_id(conf)
        if not (_is_application_flag(flag) and applied and gid):
            continue
        if _is_duplicate_row(notes):
            continue
        company = _sheet_field(row, "Company", "company")
        role = _sheet_field(row, "Role", "role")
        if gid in seen_gmail:
            continue
        rkey = _role_key(company, role)
        if rkey != "|" and rkey in seen_role:
            continue
        seen_gmail.add(gid)
        if rkey != "|":
            seen_role.add(rkey)
        items.append({
            "row": sheet_row,
            "company": company,
            "role": role,
            "applied_date": applied.isoformat(),
            "gmail_id": gid,
        })
    items.sort(key=lambda x: (x["applied_date"], x["row"]))
    return items


def _sheet_roles_by_gmail(queue: Path) -> dict[str, dict]:
    """Map Gmail message id -> Jobs Sheet company/role when the sheet has one."""
    sheet_rows, _src = load_jobs_sheet_for_count(queue)
    out = {}
    for idx, row in enumerate(sheet_rows, start=2):
        gid = _gmail_id(_sheet_field(row, "Confirmation", "confirmation"))
        if not gid or gid in out:
            continue
        out[gid] = {
            "company": _sheet_field(row, "Company", "company"),
            "role": _sheet_field(row, "Role", "role"),
            "row": _sheet_field(row, "row", "Row", "sheet_row") or str(idx),
        }
    return out


def receipts(queue: Path, today: dt.date, now: dt.datetime | None = None) -> dict:
    """Count classified ledger receipts in the daily-results window and the week."""
    import apply_receipt_reconcile as arr
    if now is None:
        now = dt.datetime.combine(today, dt.time(20, 15), tzinfo=ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    else:
        now = now.astimezone(ET)
    start, end = arr.daily_results_window(now)
    w0 = week_start(end.date())
    week_start_ts = dt.datetime.combine(w0, dt.time.min, tzinfo=ET)
    bet_start_ts = dt.datetime.combine(BET_START, dt.time.min, tzinfo=ET)
    roles = _sheet_roles_by_gmail(queue)
    items = []
    for rec in arr.classified_ledger_receipts(queue, start=week_start_ts, end=end):
        ts = rec.get("_ts")
        mid = rec.get("message_id") or ""
        sheet = roles.get(mid.lower(), {}) if mid else {}
        day = ts.date().isoformat() if ts else ""
        items.append({
            "row": sheet.get("row") or "",
            "company": rec.get("company") or sheet.get("company") or "",
            "role": sheet.get("role") or rec.get("role") or "",
            "applied_date": day,
            "gmail_id": mid,
            "confirmed_at": rec.get("confirmed_at") or "",
            "subject": rec.get("subject") or "",
        })
    today_items = []
    for rec in arr.classified_ledger_receipts(queue, start=start, end=end):
        mid = rec.get("message_id") or ""
        today_items.append(mid)
    today_set = set(today_items)
    week = items  # already windowed to week_start .. end
    today_n = len(today_set)
    wtd = len(week)
    since = sum(1 for i in week if (i.get("applied_date") or "") >= BET_START.isoformat())
    by_day = {d: sum(1 for i in week if i["applied_date"] == d)
              for d in sorted({i["applied_date"] for i in week if i["applied_date"]})}
    return {
        "today": today_n,
        "week_to_date": wtd,
        "since_bet_start": since,
        "week_start": w0.isoformat(),
        "target_week": WEEKLY_TARGET,
        "pct_of_week_target": round(100.0 * wtd / WEEKLY_TARGET, 1),
        "by_day": by_day,
        "counted_rows": week,
        "today_gmail_ids": today_items,
        "window": {"start": start.strftime("%Y-%m-%d %H:%M ET"), "end": end.strftime("%Y-%m-%d %H:%M ET")},
        "source": ("classified Gmail receipts in state/apply-receipts-ledger.tsv "
                   "(shared apply_receipt_reconcile classifier; security-code and verification excluded; "
                   f"today window {start.strftime('%Y-%m-%d %H:%M')} to {end.strftime('%Y-%m-%d %H:%M')} ET)"),
    }


def handoff_receipted(queue: Path) -> dict:
    """Receipted share of the handoffs/sent.tsv rows dated Dec 2-4 (the 20 rows Jobs asked about)."""
    import apply_receipt_reconcile as arr
    import handoff_reconcile as hr
    rows = []
    for r in hr._tsv(queue / "handoffs" / "sent.tsv"):
        if len(r) < 6:
            continue
        d = _day(r[0])
        # Frozen cohort: the 20 rows that existed when the bet started (Dec 4 8:07 PM ET). Later Dec 4 handoffs
        # count in apps_sent_receipted, not in this audit cohort.
        if d and HANDOFF_WINDOW[0] <= d <= HANDOFF_WINDOW[1] and str(r[0])[:16] < HANDOFF_COHORT_CUTOFF:
            rows.append(r)
    apps = [r for r in rows if str(r[5]).startswith("http") and not str(r[3]).startswith("alt:")
            and arr.is_application_handoff(r[5], r[4], r[6] if len(r) > 6 else "")]
    uniq = {}
    for r in apps:
        uniq.setdefault(arr._norm_url(r[5]), r)
    ledger = _tsv(queue / arr.LEDGER_REL)
    tickets = {x.get("ticket") for x in ledger if x.get("matched") == "handoff"}
    rollup = _tsv(queue / "handoffs" / "apply.tsv")
    got = set()
    for key, r in uniq.items():
        co = arr._norm_name(r[3])
        if any(arr._norm_url(x.get("url") or "") == key and (x.get("proof") or "").strip() for x in rollup):
            got.add(key)
        elif r[1] in tickets and any(co and len(co) >= 4 and co in arr._norm_name(
                (x.get("company") or "") + " " + (x.get("subject") or ""))
                for x in ledger if x.get("ticket") == r[1]):
            got.add(key)
    n_rows = len(rows)
    return {
        "window": f"{HANDOFF_WINDOW[0]} to {HANDOFF_WINDOW[1]}",
        "sent_rows": n_rows,
        "application_rows": len(apps),
        "unique_application_handoffs": len(uniq),
        "receipted": len(got),
        "receipted_pct_of_rows": round(100.0 * len(got) / n_rows, 1) if n_rows else 0.0,
        "receipted_pct_of_applications": round(100.0 * len(got) / len(uniq), 1) if uniq else 0.0,
        "receipted_companies": sorted(uniq[k][3] for k in got),
        "non_application_rows": n_rows - len(apps),
    }


def intros(queue: Path) -> dict:
    tid = ""
    p = queue / INTRO_TICKET_FILE
    if p.is_file():
        tid = p.read_text().strip()
    n = 0
    for r in _tsv(queue / "sent-ledger.tsv"):
        d = _day(r.get("sent_at_et"))
        if not d or d < BET_START:
            continue
        blob = " ".join(str(r.get(k) or "") for k in ("task", "source"))
        if (tid and tid in blob) or "top20-intro" in blob:
            if (r.get("status") or "").lower() in {"sent", "delivered"}:
                n += 1
    return {"attempted": n, "target": 20, "ticket": tid,
            "note": "sends wait on Rodney's one-time OK of the top-20 list"}


def gmail_replies(queue: Path, today: dt.date, companies: set[str], use_gmail: bool = True) -> dict:
    w0 = week_start(today)
    out = {"week_to_date": 0, "threads": [], "source": "gmail_read.py narrow query", "error": ""}
    if not use_gmail:
        out["error"] = "gmail skipped (--no-gmail)"
        return out
    import apply_receipt_reconcile as arr
    import gmail_read
    q = (f"after:{w0.strftime('%Y/%m/%d')} -from:me -category:promotions -category:social "
         '("next steps" OR "your availability" OR "phone screen" OR interview OR "schedule a call" '
         'OR "speak with you" OR "would love to chat")')
    try:
        res = gmail_read.read_gmail(q, queue=queue, key="replies", timeout=110)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out
    r = (res.get("results") or {}).get("replies") or {}
    if not res.get("ok") or r.get("error") or r.get("complete") is False:
        out["error"] = str(r.get("error") or res.get("error") or "incomplete")[:200]
        return out
    threads = {}
    for m in r.get("rows") or []:
        subj = m.get("subject") or ""
        text = " ".join((subj, m.get("snippet") or "", m.get("body") or ""))
        if arr.REJECT_RX.search(text) or arr.is_application_received(m):
            continue
        if not REPLY_RX.search(text):
            continue
        if AUTO_RX.search(subj):
            continue
        senders = m.get("senders") or []
        hit = ""
        for snd in senders:
            email = (snd.get("email") or "").lower()
            domain = email.split("@")[-1]
            if any(domain.endswith(x) for x in PLATFORM_DOMAINS):
                label = ""
            else:
                label = arr._norm_name(domain.split(".")[-2] if domain.count(".") >= 1 else domain)
            name = arr._norm_name(snd.get("name") or "")
            for c in companies:
                if len(c) < 5:
                    continue
                if (label and (label == c or (len(label) >= 5 and (label in c or c in label)))) or (name and c in name):
                    hit = c
                    break
            if hit:
                break
        if not hit:
            continue
        threads.setdefault(hit, {"company": hit, "subject": subj[:120]})
    out["threads"] = list(threads.values())
    out["week_to_date"] = len(threads)
    out["unit"] = "companies with a human recruiter or hiring reply this week"
    return out


def interviews(queue: Path, today: dt.date) -> dict:
    w0 = week_start(today)
    events = {}
    try:
        data = json.loads((queue / "state" / "upcoming-meetings.json").read_text())
        for e in data.get("meetings") or []:
            title = e.get("title") or ""
            d = _day(e.get("start"))
            if d and INTERVIEW_RX.search(title):
                events[(d, re.sub(r"\W+", "", title.lower())[:24])] = {"date": d, "title": title}
    except (OSError, ValueError):
        pass
    for line in (queue / "MEETINGS.tsv").read_text(errors="replace").splitlines() if (queue / "MEETINGS.tsv").is_file() else []:
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        d = _day(parts[0])
        title = parts[2]
        if d and INTERVIEW_RX.search(title) and not re.search(r"\b(paused|canceled|cancelled|postponed)\b", title, re.I):
            events.setdefault((d, re.sub(r"\W+", "", title.lower())[:24]), {"date": d, "title": title})
    try:
        import meeting_cancellations as mc
        entries = mc.load(queue)
    except Exception:  # noqa: BLE001
        entries, mc = [], None
    kept = []
    seen_slot = set()
    for e in sorted(events.values(), key=lambda x: (x["date"], x["title"])):
        row = {"title": e["title"], "start": e["date"].isoformat()}
        if mc is not None and entries and mc.is_canceled(row, entries):
            continue
        # One per company per day (calendar and MEETINGS.tsv often both list it).
        co = re.split(r"\W+", re.sub(r"(?i)^\s*(\[[^]]*\]\s*)?(interview|call|screen)\s+(with\s+)?", "", e["title"]).strip())[0].lower()
        if (e["date"], co) in seen_slot:
            continue
        seen_slot.add((e["date"], co))
        # Never put a phone number into the scoreboard.
        safe = re.sub(r"\+?1?[\s.(-]*\d{3}[\s.)-]*\d{3}[\s.-]*\d{4}", "[number]", e["title"])
        kept.append({"date": e["date"].isoformat(), "title": re.sub(r"\s*\(.*$", "", safe)[:80]})
    wtd = [k for k in kept if w0.isoformat() <= k["date"] <= today.isoformat()]
    goal = [k for k in kept if BET_START.isoformat() <= k["date"] <= GOAL_DATE.isoformat()]
    return {"week_to_date": len(wtd), "toward_goal": len(goal), "goal": INTERVIEW_TARGET,
            "goal_window": f"{BET_START} to {GOAL_DATE}", "events": goal or wtd,
            "source": "state/upcoming-meetings.json + MEETINGS.tsv, minus state/meeting_cancellations.json"}


def lane_counts(queue: Path, today: dt.date) -> dict:
    """ATS-receipted applications per Mini lane today (receipt matched to a handoff ticket)."""
    import apply_receipt_reconcile as arr
    import handoff_reconcile as hr
    agent_of = {}
    for r in hr._tsv(queue / "handoffs" / "sent.tsv"):
        if len(r) >= 3:
            agent_of[r[1]] = (r[2] or "").strip().lower()
    out = {"dots": 0, "instinct": 0, "headless": 0, "other_or_unmatched": 0, "target_per_lane": DAILY_LANE_TARGET}
    for x in _tsv(queue / arr.LEDGER_REL):
        if _day(x.get("confirmed_at")) != today:
            continue
        lane = agent_of.get(x.get("ticket") or "", "")
        if x.get("matched") == "handoff" and lane in out:
            out[lane] += 1
        elif "apply-auto" in (x.get("ticket") or ""):
            out["headless"] += 1
        else:
            out["other_or_unmatched"] += 1
    return out


def build(queue: Path, now: dt.datetime | None = None, use_gmail: bool = True) -> dict:
    import apply_receipt_reconcile as arr
    now = now or now_et()
    today = now.date()
    rc = receipts(queue, today, now=now)
    companies = {arr._norm_name(x.get("company") or "") for x in _tsv(queue / arr.LEDGER_REL)}
    for row in arr.load_sheet_rows(arr.newest_sheet_csv(queue) or Path("/nonexistent")):
        st = " ".join(str(row.get(k) or "") for k in ("Status", "Is application")).lower()
        if re.search(r"applied|submitted|confirmation|received|interview|\btrue\b|\byes\b", st):
            companies.add(arr._norm_name(row.get("Company") or ""))
    companies.discard("")
    return {
        "bet": BET_ID,
        "date": today.isoformat(),
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "apps_sent_receipted": rc,
        "lanes_today": lane_counts(queue, today),
        "handoffs_dec2_4": handoff_receipted(queue),
        "intros_attempted": intros(queue),
        "replies": gmail_replies(queue, today, companies, use_gmail=use_gmail),
        "interviews_scheduled": interviews(queue, today),
    }


def write(queue: Path, entry: dict, dry_run: bool = False) -> Path:
    path = Path(queue) / OUT_REL
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text())
        except ValueError:
            data = {}
    data.setdefault("bet", BET_ID)
    data.setdefault("entries", {})
    data["entries"][entry["date"]] = entry
    data["latest"] = entry["date"]
    if not dry_run:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(path)
    return path


def readback_line(queue: Path, date: str) -> str:
    data = json.loads((Path(queue) / OUT_REL).read_text())
    e = data["entries"][date]
    a, h, i, r = e["apps_sent_receipted"], e["handoffs_dec2_4"], e["interviews_scheduled"], e["replies"]
    return (f"date={date} receipted_today={a['today']} receipted_wtd={a['week_to_date']}/{a['target_week']} "
            f"handoffs_dec2_4={h['receipted']}/{h['sent_rows']} rows ({h['receipted_pct_of_rows']}%) "
            f"{h['receipted']}/{h['unique_application_handoffs']} apps ({h['receipted_pct_of_applications']}%) "
            f"intros={e['intros_attempted']['attempted']}/20 replies_wtd={r['week_to_date']}"
            f"{' gmail_error=' + r['error'][:60] if r.get('error') else ''} "
            f"interviews_wtd={i['week_to_date']} toward_goal={i['toward_goal']}/{i['goal']} by {GOAL_DATE}")


def refresh_ledger(queue: Path) -> dict:
    """Read-only Gmail pass that upserts state/apply-receipts-ledger.tsv right before the 9 PM write.
    No Sheet writes, no outbox, no sends. Errors leave the ledger as it was."""
    import apply_receipt_reconcile as arr
    import handoff_reconcile as hr
    now = now_et()
    try:
        if arr.in_browser_quiet_window(now):
            return {"skipped": "browser quiet window"}
        mail = hr.fetch_mail(queue)
        sent = arr.load_sent(queue, now, 14)
        csvp = arr.newest_sheet_csv(queue)
        sheet_rows = arr.load_sheet_rows(csvp) if csvp else []
        rows = arr.build_receipt_ledger(sent, mail, now, sheet_rows)
        return {"mail": len(mail), **(arr.write_receipt_ledger(queue, rows) or {})}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Job-search bet scoreboard")
    ap.add_argument("--queue", type=Path, default=QUEUE)
    ap.add_argument("--no-gmail", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if not args.no_gmail:
        refresh = refresh_ledger(args.queue)
    else:
        refresh = {"skipped": "no-gmail"}
    entry = build(args.queue, use_gmail=not args.no_gmail)
    entry["ledger_refresh"] = refresh
    if args.dry_run:
        print(json.dumps(entry, indent=2))
        return 0
    write(args.queue, entry)
    line = readback_line(args.queue, entry["date"])
    from mini_watch_common import log_event
    log_event(args.queue, "bets-scoreboard", "bets-scoreboard-readback", line)
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
