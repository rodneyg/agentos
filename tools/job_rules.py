#!/usr/bin/env python3
"""Job campaign rules: the one source for every job filter (Rodney t1459u, Nov 26 2026).

Values live in config/policy_rules.json under "job_campaign" and load through policy.load_rules().
apply_guard, apply_stager, apply_prefilter, build_batch, econ_supply and the apply/jobs briefs read
them from here. Do not hard-code a posting-age window, pay floor or company cap anywhere else.
Free-text answers and cover letters use config/application_reference_answers.md (t1491u, t1492u).
Instinct and Dots briefs must inline reference_answers_brief() and must not include a local path.

Root cause this fixes (PM t1459u): Rodney's campaign rule (Nov 24 iMessage, restated Nov 25 and
Nov 26) allows postings up to three months old. apply_guard kept a 30-day default and treated the
three-month window as an opt-in "hiringcafe" campaign, build_batch hard-coded 30 days, and two
econ_supply scouts plus the jobs-daily brief said 14 days. Audits that called the guard without the
flag excluded eligible roles.

    python3 tools/job_rules.py            print the resolved rules and today's cutoff
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = ZoneInfo("America/Detroit")

# Fallback only if config/policy_rules.json cannot be read. Must match the JSON (a test checks this).
DEFAULTS = {
    "max_posting_age_months": 3,
    "salary_floor_usd": 150000,
    "desired_salary_answer_usd": 200000,
    "company_cap": 2,
    "location": "US remote",
    "min_seniority": "Senior",
    "skip_if_required": ["intro_video", "home_address"],
}


def phone_fill_allowed() -> bool:
    """jobbet Dec 4 2026 8:09 PM ET: Rodney approved filling a required phone field with the number already
    saved in the application profile or answers. Address stays blocked. Off again if "phone" returns to
    skip_if_required in config/policy_rules.json."""
    try:
        r = rules()
    except Exception:  # noqa: BLE001
        return False
    if "phone" in (r.get("skip_if_required") or []):
        return False
    return bool((r.get("phone_fill") or {}).get("allowed", True))


def phone_answer_paths(queue: Path | None = None) -> list[Path]:
    """Canonical application profile first, then standing answers."""
    root = Path(queue) if queue else Path.home() / "agent-queue"
    return [root / "candidate" / "application_answers.md", root / "application_answers.md"]


def phone_on_file(queue: Path | None = None) -> bool:
    """True when a saved phone number exists in the application profile or answers.
    Never returns or logs the number."""
    import re
    rx = re.compile(r"(?im)^-\s*Phone:\s*(.+)$")
    for path in phone_answer_paths(queue):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = rx.search(text)
        if m and len(re.sub(r"\D", "", m.group(1))) >= 10:
            return True
    return False



def rules() -> dict:
    data = {}
    try:
        import policy
        data = policy.load_rules().get("job_campaign") or {}
    except Exception:  # noqa: BLE001 - fall back to DEFAULTS, never to a narrower value
        data = {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in dict(data).items() if not str(k).startswith("_")})
    return out


def _today(today=None) -> dt.date:
    if today is None:
        return dt.datetime.now(ET).date()
    if isinstance(today, dt.datetime):
        if today.tzinfo is None:
            today = today.replace(tzinfo=ET)
        return today.astimezone(ET).date()
    return today


def months_back(day: dt.date, months: int) -> dt.date:
    y, m = day.year, day.month - int(months)
    while m <= 0:
        m += 12
        y -= 1
    return dt.date(y, m, min(day.day, calendar.monthrange(y, m)[1]))


def max_posting_age_months() -> int:
    return int(rules()["max_posting_age_months"])


def posting_cutoff(today=None) -> dt.date:
    """Oldest allowed original publish date (inclusive), in Eastern time."""
    return months_back(_today(today), max_posting_age_months())


def max_posting_age_days(today=None) -> int:
    """Calendar-month window expressed in days for today (Nov 26 2026 -> Aug 26 -> 92 days)."""
    t = _today(today)
    return (t - posting_cutoff(t)).days


def posting_age_ok(posted, today=None) -> bool:
    if isinstance(posted, dt.datetime):
        posted = posted.astimezone(ET).date() if posted.tzinfo else posted.date()
    return posted >= posting_cutoff(today)


def salary_floor() -> int:
    return int(rules()["salary_floor_usd"])


def company_cap() -> int:
    return int(rules()["company_cap"])


def earliest_start_days() -> int:
    return int(rules().get("earliest_start_days") or 14)


def earliest_start(today=None) -> dt.date:
    """First date Rodney is available to start: earliest_start_days after the apply day."""
    return _today(today) + dt.timedelta(days=earliest_start_days())


def window_phrase() -> str:
    m = max_posting_age_months()
    return "1 month" if m == 1 else f"{m} months"


def main() -> int:
    r = rules()
    r["today_cutoff"] = posting_cutoff().isoformat()
    r["today_max_age_days"] = max_posting_age_days()
    print(json.dumps(r, indent=2))
    return 0


REFERENCE_ANSWERS_REL = "config/application_reference_answers.md"


def reference_answers_path(queue: Path | None = None) -> Path:
    root = Path(queue) if queue else TOOLS.parent
    return root / REFERENCE_ANSWERS_REL


def reference_answers_brief() -> str:
    """Inline guidance for Instinct/Dots iMessage briefs. No local paths and no business entity token."""
    return (
        "Free-text answers and cover letters: use as inspiration only, never copy verbatim, "
        "and never reuse the FormerCo why-join text for another company. Lead with mission fit "
        "specific to this company, quantify impact, and keep the writing short and in Rodney's "
        "plain voice. Never mention any side company, side work or outside business. "
        "Do not apply to FormerCo or PartnerCo. Cover letters must follow this same style."
    )



if __name__ == "__main__":
    raise SystemExit(main())
