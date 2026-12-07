#!/usr/bin/env python3
"""Keep the Claude window stocked with economic Mini-only tickets until 06:00 ET.

Called from econ_supply.check (headless_guard every 30 min). Stages follow-up
work from verified 11/24 scouts first, then unused scout slices, through
overnight_topup helpers plus a Codex-hold bypass: these tickets run on the
Claude window (LANE=headless until the supervisor claims them) and must not
wait on the Codex budget.

Never sends, never applies, never purchases, never touches everyday Chrome.
No contact on Thu Nov 26. No public posts promoting SafeDose or Phantom.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

ET = dt.timezone(dt.timedelta(hours=-5))
FLOOR_MIN = 120
WANT_MIN = 240
CUTOFF_HOUR = 6  # stop auto-staging at 06:00 ET
T_RE = re.compile(r"^(T-\d+|OS-\d+)-(.+)$")

RULES = (
    "Mini execution only. No everyday Chrome, no computer-use, no Messages, no purchases, "
    "no job-application submits, and no public posts promoting SafeDose or Phantom. "
    "Do not contact anyone on Thursday Nov 26, 2026 (drafts may be staged through "
    "tools/send_queue.py, which enforces the holiday hold, caps, suppression, and exclusions). "
    "Never contact Person-02, Person-01, FormerCo, PartnerCo, Company-04, or any company "
    "in an active interview thread (Company-01, Company-02, Company-03, Company-05, Company-06, Company-07, Company-08). "
    "Never reply to Person-61 directly. No intro-video applications. Job roles must meet "
    "no-degree, $170K floor, US remote, Senior+. Write RESULT.md with STATUS: SUCCESS, BLOCKED, "
    "or FAILED, counts, evidence paths, and ## How we verified naming at least two independent checks."
)

# t1392u item 4 (PM-011/012/026/028/057/058): one central reservation ledger instead of start-of-job seen lists.
DISCOVERY_PROTOCOL = (
    "Discovery protocol (one shared ledger, t1392u): before researching any company, buyer, lead or opportunity, run "
    "python3 ~/agent-queue/tools/source_coverage.py reserve --queue ~/agent-queue --agent YOUR_TASK_ID "
    "--kind company|person|opportunity|source VALUE ... with the company domain, the person's LinkedIn URL or email, "
    "or the opportunity URL. Reserve at the moment you pick each entity, never from a list taken at the start of the job. "
    "Skip every value it prints as skipped: held-by-other means a live sibling owns it; fresh-findings means it was "
    "researched in the last 7 days, so read it with findings-get and reuse it instead of re-researching. After each "
    "entity, record what you learned with findings-put (--summary, --source-url, --sector, --source) whether or not it "
    "qualified. Run source_coverage.py recent --queue ~/agent-queue first and prefer sectors and sources with low or "
    "zero counts in the last 7 days. Outreach drafts must pass python3 ~/agent-queue/tools/copy_gate.py check "
    "(named decision maker with a sourced title, specific offer, sourced personalization, Topic - Name subject, no dashes). "
    "Outreach voice (Rodney, t1415u, from the Person-33 anecdote): open with the concrete reason for writing, in Rodney's plain voice, short and specific, no compliments. Never open with 'your post on X caught my eye', 'I came across your', 'I was impressed by' or 'I hope this finds you well', never summarize the recipient's own content back to them, and never send a job ask to an individual engineer at a company Rodney applied to (recruiters and hiring managers for a stated open role only). Check each draft with python3 ~/agent-queue/tools/copy_gate.py spam --body-file FILE."
)
RULES = RULES + " " + DISCOVERY_PROTOCOL

STANDING_VERIFY = r"""#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -Eq '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -q '## How we verified' RESULT.md
test -d evidence
# At least one evidence file and an independent check named in RESULT
n=$(find evidence -type f ! -name '.*' | wc -l | tr -d ' ')
test "$n" -ge 1
"""


def now_et(ts=None):
    if ts is not None:
        return ts if ts.tzinfo else ts.replace(tzinfo=ET)
    return dt.datetime.now(ET)


def catalog():
    """Follow-ups first (verified 11/24 scout yields), then unused scout slices."""
    items = [
        dict(
            slug="econ-noncaptcha-ats-qualify-roles-and-drafts",
            title="Qualify T-14359 non-captcha ATS roles and write answer packets",
            purpose="Turn the 164-row T-14359 ATS scrape into a short list of roles that meet Rodney's bar and ready-to-use application drafts.",
            outcome="qualified.tsv of roles that are still live and meet no-degree, $170K floor, US remote, Senior+, with intro-video and excluded companies dropped; answer packets for the top 8 in evidence/packets/; official ATS work is left for a later apply-auto ticket.",
            verify="Read RESULT.md and evidence/*.tsv; confirm every kept role meets the four criteria; confirm excluded companies are absent; confirm no submit took place; run VERIFY.sh.",
            estimate=35,
            source="T-14359 evidence",
            extra=(
                "Read ~/T-14359-econ-scout-noncaptcha-ats-senior-roles/evidence/ (and RESULT.md). "
                "Re-check each promising posting is still open. Score fit 1-5. Write evidence/qualified.tsv "
                "(company, role, url, salary_or_band, remote, seniority, degree_required, fit, notes) and "
                "evidence/drafts/ for the top 8. Official ATS work is left for a later apply-auto ticket."
            ),
        ),
        dict(
            slug="econ-vc-portfolio-roles-application-drafts",
            title="Write application drafts for the T-14360 qualified VC-portfolio roles",
            purpose="Turn the six T-14360 qualified opportunities into complete application answer packets.",
            outcome="For each still-open qualified role, a draft packet in evidence/drafts/; dropped rows logged; official ATS work is left for a later apply-auto ticket.",
            verify="Compare drafts to T-14360 qualified opportunities; confirm still-open checks; confirm exclusions dropped; run VERIFY.sh.",
            estimate=30,
            source="T-14360 evidence",
            extra=(
                "Read ~/T-14360-econ-scout-vc-portfolio-job-boards-roles/RESULT.md and evidence/. "
                "Reconfirm each of the 6 opportunities is still open and still meets the job bar. "
                "Write a complete answer draft per role. Do not submit."
            ),
        ),
        dict(
            slug="econ-hn-november-email-apply-packet",
            title="Finish the November HN email-apply packet from T-14361",
            purpose="Complete and independently re-check the HN Who's Hiring email-apply packet, adding any missed qualifying roles.",
            outcome="evidence/roles.tsv and evidence/drafts/ cover every still-open November HN role that meets the bar; drafts only, no sends.",
            verify="Spot-check at least two live HN threads or postings; confirm drafts have no em/en dashes and no excluded companies; run VERIFY.sh.",
            estimate=30,
            source="T-14361 evidence",
            extra=(
                "Read ~/T-14361-econ-scout-hn-november-email-apply-roles/. Improve or complete drafts. "
                "If a public business email is present, stage ONLY through tools/send_queue.py. Do not send."
            ),
        ),
        dict(
            slug="econ-vibecode-app-rescue-buyer-leads-drafts",
            title="Draft first-touch notes for T-14362 vibe-code rescue buyer leads",
            purpose="Convert the two T-14362 buyer leads into send_queue drafts, including the explicit paid request.",
            outcome="evidence/leads.tsv plus first-touch drafts staged only through send_queue for any public business contact; outreach sent: 0.",
            verify="Read T-14362 evidence and the new drafts; confirm send_queue staging without a send; run VERIFY.sh.",
            estimate=25,
            source="T-14362 evidence",
            extra=(
                "Read ~/T-14362-econ-scout-vibecode-app-rescue-buyer-leads/. Write a 3-5 sentence first-touch "
                "draft for each lead with a public business contact. Stage only through tools/send_queue.py. Do not send or post."
            ),
        ),
        dict(
            slug="econ-fractional-network-consult-application-packets",
            title="Write Contra, Pangea, and A.Team application packets from T-14363",
            purpose="Finish application packets for the fractional networks T-14363 qualified, leaving account creation to Rodney.",
            outcome="evidence/packets/ with a complete profile and application draft for each of Contra, Pangea, and A.Team (or whoever T-14363 qualified); a needs-rodney.tsv for any signup step; no accounts created.",
            verify="Packets exist, no signup took place, needs-rodney rows are explicit; run VERIFY.sh.",
            estimate=30,
            source="T-14363 evidence",
            extra=(
                "Read ~/T-14363-econ-scout-fractional-network-consult-applications/. Write complete packets. "
                "Do not create accounts or pass the Needs Rodney gate."
            ),
        ),
        dict(
            slug="econ-stale-app-rebuild-buyer-leads-drafts",
            title="Draft first-touch notes for T-14364 stale-app rebuild buyer leads",
            purpose="Convert the five T-14364 leads into send_queue first-touch drafts.",
            outcome="evidence/leads.tsv and send_queue-staged drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Five leads accounted for; drafts match public contacts; no send; run VERIFY.sh.",
            estimate=30,
            source="T-14364 evidence",
            extra=(
                "Read ~/T-14364-econ-scout-stale-app-rebuild-buyer-leads/. Stage first-touch drafts only through "
                "tools/send_queue.py. Do not send."
            ),
        ),
        dict(
            slug="econ-ai-implementation-partnership-leads-drafts",
            title="Write application drafts for T-14365 AI implementation partner programs",
            purpose="Turn the 12 T-14365 partnership opportunities into complete application drafts for the best free programs.",
            outcome="evidence/qualified.tsv of still-open free or low-friction programs and evidence/drafts/ for the top 4; official ATS work is left for a later apply-auto ticket.",
            verify="Confirm each drafted program is free to apply and still open; exclusions dropped; no submit; run VERIFY.sh.",
            estimate=35,
            source="T-14365 evidence",
            extra=(
                "Read ~/T-14365-econ-scout-ai-implementation-partnership-leads/. Prefer programs that do not require "
                "a paid partnership fee. Do not submit."
            ),
        ),
        dict(
            slug="econ-bto-podcast-sponsor-lookalike-leads-drafts",
            title="Stage sponsor pitch drafts from the T-14366 BTO lookalikes",
            purpose="Write first-touch sponsor pitches for the three T-14366 qualified lookalike sponsors.",
            outcome="evidence/pitches/ plus send_queue staging for each public business contact; outreach sent: 0.",
            verify="Each pitch maps to a T-14366 qualified row; no send; holiday and exclusion rules respected; run VERIFY.sh.",
            estimate=25,
            source="T-14366 evidence",
            extra=(
                "Read ~/T-14366-econ-scout-bto-podcast-sponsor-lookalike-leads/. Stage pitches only through "
                "tools/send_queue.py. Do not send. Do not contact anyone on Thu Nov 26."
            ),
        ),
        dict(
            slug="econ-bto-patreon-crosspromo-partnership-leads-drafts",
            title="Stage cross-promo pitch drafts from the T-14367 Patreon leads",
            purpose="Write first-touch cross-promo pitches for the best of the 15 T-14367 partnership leads.",
            outcome="evidence/pitches/ and send_queue staging for up to 6 fit>=4 leads with a public contact; outreach sent: 0.",
            verify="Pitches match T-14367 rows; no SafeDose or Phantom promotion; no send; run VERIFY.sh.",
            estimate=30,
            source="T-14367 evidence",
            extra=(
                "Read ~/T-14367-econ-scout-bto-patreon-crosspromo-partnership-leads/. Stage only through "
                "tools/send_queue.py. Do not send. Do not promote SafeDose or Phantom."
            ),
        ),
        dict(
            slug="econ-scout-producthunt-upcoming-no-ios-consult-leads",
            title="Scout Product Hunt upcoming and shipped apps with no iOS app for consulting leads",
            purpose="Find recently launched or upcoming Product Hunt products that have a web app but no iOS app, and qualify them as consulting buyers.",
            outcome="evidence/leads.tsv of up to 12 qualified products (name, url, hunt_url, gap, contact, fit 1-5, angle) and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each lead URL is live; no excluded companies; drafts only through send_queue; run VERIFY.sh.",
            estimate=35,
            source="t1238u claude feed scout",
            extra="Use public Product Hunt pages only. Do not create a Product Hunt account. Do not send.",
        ),
        dict(
            slug="econ-scout-wellfound-contract-ai-mobile-consult-leads",
            title="Scout Wellfound contract or fractional AI and mobile roles as consulting buyers",
            purpose="Find companies posting contract, fractional, or freelance AI, LLM, iOS, or React Native roles and qualify them as consulting buyers rather than job applications.",
            outcome="evidence/leads.tsv of up to 12 companies (company, role, url, contract_signal, contact, fit, angle) and send_queue drafts for fit>=4 with a public business email; official ATS work is left for a later apply-auto ticket.",
            verify="Roles are contract or fractional, not full-time applies; exclusions dropped; no send or apply; run VERIFY.sh.",
            estimate=35,
            source="t1238u claude feed scout",
            extra="This is buyer and consulting qualification, not an apply-auto ticket. Official ATS work is left for a later apply-auto ticket.",
        ),
        dict(
            slug="econ-scout-github-sponsors-maintainer-tooling-buyer-leads",
            title="Scout GitHub Sponsors maintainers who are asking for tooling or app help",
            purpose="Find maintainers with public GitHub Sponsors pages or recent issues who want a dashboard, mobile app, or automation built, and qualify them as buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified maintainers and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each lead has a public source URL; no send; run VERIFY.sh.",
            estimate=30,
            source="t1238u claude feed scout",
            extra="Public GitHub pages only. Do not open PRs on their repos. Do not send.",
        ),
        dict(
            slug="econ-scout-indiehackers-milestone-buyer-leads",
            title="Scout Indie Hackers milestone posts for buyer-intent product work",
            purpose="Find recent Indie Hackers posts where a founder just shipped, hit revenue, or asked for help finishing an app, and qualify them as buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified founders and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each post URL is live; drafts only through send_queue; run VERIFY.sh.",
            estimate=30,
            source="t1238u claude feed scout",
            extra="Public Indie Hackers pages only. Do not create an account. Do not send or post.",
        ),
        dict(
            slug="econ-scout-microconf-tinyseed-portfolio-consult-leads",
            title="Scout MicroConf and TinySeed portfolio companies as consulting buyers",
            purpose="Qualify MicroConf / TinySeed portfolio companies that are shipping product and likely short on engineering capacity.",
            outcome="evidence/leads.tsv of up to 12 companies (company, url, portfolio_source, need, contact, fit, angle) and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each company is on a public portfolio page; exclusions dropped; no send; run VERIFY.sh.",
            estimate=35,
            source="t1238u claude feed scout",
            extra="Public portfolio and company sites only. Do not send.",
        ),
        dict(
            slug="econ-scout-g2-capterra-alternative-seeker-buyer-leads",
            title="Scout G2 and Capterra alternative-seeker reviews for buyer-intent leads",
            purpose="Find recent public reviews or comparison threads where a team says they are switching tools and need help implementing or building the replacement.",
            outcome="evidence/leads.tsv of up to 10 qualified teams and send_queue drafts for fit>=4 with a public business contact; outreach sent: 0.",
            verify="Each source URL is live; no send; run VERIFY.sh.",
            estimate=30,
            source="t1238u claude feed scout",
            extra="Public review pages only. Do not create G2 or Capterra accounts. Do not send.",
        ),
        dict(
            slug="econ-scout-shopify-app-review-gap-buyer-leads",
            title="Scout Shopify app review gaps for implementation and rescue buyer demand",
            purpose="Find Shopify apps with recent 1-2 star reviews about broken features, missing reports, or failed onboarding, and qualify store owners or app makers as buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified leads and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each review or app URL is live; no send; no public reply posted; run VERIFY.sh.",
            estimate=30,
            source="t1238u claude feed scout",
            extra="Public Shopify App Store pages only. Do not post reviews or replies. Do not send.",
        ),
        dict(
            slug="econ-scout-reddit-forhire-hiring-consult-leads",
            title="Scout public Reddit hiring threads for contract AI and mobile work",
            purpose="Find recent public r/forhire, r/hiring, or similar posts asking for a contract AI, LLM, iOS, or full-stack builder, and qualify them as consulting leads.",
            outcome="evidence/leads.tsv of up to 10 qualified posts and send_queue drafts for fit>=4 with a public contact method; outreach sent: 0; no Reddit posts or comments made.",
            verify="Each Reddit URL is live; no post or comment was made; no send; run VERIFY.sh.",
            estimate=30,
            source="t1238u claude feed scout",
            extra="Read-only. Use a clean isolated browser if needed. Do not post or comment. Do not send.",
        ),
        dict(
            slug="econ-scout-yc-work-at-a-startup-new-roles-qualify",
            title="Qualify new Work at a Startup roles against Rodney's bar and draft answers",
            purpose="List recently posted Work at a Startup roles that meet no-degree, $170K floor, US remote, Senior+, and write application drafts for the top matches.",
            outcome="evidence/qualified.tsv and evidence/drafts/ for up to 8 roles; excluded companies dropped; official ATS work is left for a later apply-auto ticket.",
            verify="Each role meets the four criteria; no submit; run VERIFY.sh.",
            estimate=35,
            source="t1238u claude feed scout",
            extra="Public Work at a Startup or company career pages only. Official ATS work is left for a later apply-auto ticket. Skip any intro-video requirement.",
        ),

        dict(
            slug="econ-scout-remoteok-contract-ai-consult-leads",
            title="Scout Remote OK contract AI and mobile roles as consulting buyers",
            purpose="Find Remote OK contract or freelance AI, LLM, iOS, or React Native postings and qualify the companies as consulting buyers.",
            outcome="evidence/leads.tsv of up to 12 qualified companies and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each posting URL is live; exclusions dropped; drafts only through send_queue; run VERIFY.sh.",
            estimate=30,
            source="t1239u claude feed reserve",
            extra="Public Remote OK pages only. Official ATS work is left for a later apply-auto ticket. Do not send.",
        ),
        dict(
            slug="econ-scout-weworkremotely-senior-roles-qualify",
            title="Qualify new We Work Remotely senior roles against Rodney's bar",
            purpose="List recently posted We Work Remotely roles that meet no-degree, $170K floor, US remote, Senior+, and write answer packets for the top matches.",
            outcome="evidence/qualified.tsv and evidence/packets/ for up to 8 roles; excluded companies dropped; official ATS work is left for a later apply-auto ticket.",
            verify="Each role meets the four criteria; run VERIFY.sh.",
            estimate=30,
            source="t1239u claude feed reserve",
            extra="Public We Work Remotely pages only. Skip intro-video requirements.",
        ),
        dict(
            slug="econ-scout-himalayas-staff-engineer-roles-qualify",
            title="Qualify Himalayas staff and principal engineer roles against Rodney's bar",
            purpose="Find Himalayas.app staff, principal, or senior+ roles that meet no-degree, $170K floor, US remote, and write answer packets for the top matches.",
            outcome="evidence/qualified.tsv and evidence/packets/ for up to 8 roles; official ATS work is left for a later apply-auto ticket.",
            verify="Each role meets the four criteria; exclusions dropped; run VERIFY.sh.",
            estimate=30,
            source="t1239u claude feed reserve",
            extra="Public Himalayas pages only.",
        ),
        dict(
            slug="econ-scout-jobicy-fractional-consult-leads",
            title="Scout Jobicy fractional and contract roles as consulting buyers",
            purpose="Find Jobicy contract, freelance, or fractional AI and mobile roles and qualify the companies as consulting buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified companies and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Roles are contract or fractional; no send; run VERIFY.sh.",
            estimate=30,
            source="t1239u claude feed reserve",
            extra="Public Jobicy pages only. Do not send.",
        ),
        dict(
            slug="econ-scout-betalist-no-mobile-consult-leads",
            title="Scout BetaList launches that have no mobile app for consulting leads",
            purpose="Find recent BetaList products with a web app but no iOS or Android app, and qualify them as consulting buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified products and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each product URL is live; no send; run VERIFY.sh.",
            estimate=30,
            source="t1239u claude feed reserve",
            extra="Public BetaList pages only. Do not create an account. Do not send.",
        ),
        dict(
            slug="econ-scout-ask-hn-buyer-intent-leads",
            title="Scout recent Ask HN posts for paid build or rescue buyer intent",
            purpose="Find recent Ask HN posts where a founder asks to hire, pay, or find help finishing an app, and qualify them as buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified posts and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each HN URL is live; no comments posted; no send; run VERIFY.sh.",
            estimate=30,
            source="t1239u claude feed reserve",
            extra="Public HN pages only. Do not post or comment. Do not send.",
        ),
        dict(
            slug="econ-scout-devto-help-wanted-consult-leads",
            title="Scout DEV Community help-wanted posts for consulting buyer leads",
            purpose="Find recent DEV.to posts asking for help building, rescuing, or taking over an app, and qualify them as consulting buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified posts and send_queue drafts for fit>=4 with a public contact; outreach sent: 0.",
            verify="Each post URL is live; no comments posted; no send; run VERIFY.sh.",
            estimate=25,
            source="t1239u claude feed reserve",
            extra="Public DEV.to pages only. Do not post or comment. Do not send.",
        ),
        dict(
            slug="econ-scout-wellfound-recently-funded-consult-leads",
            title="Scout recently funded Wellfound companies as consulting buyers",
            purpose="Find companies on public Wellfound or career pages that recently raised and are likely short on engineering capacity, and qualify them as consulting buyers.",
            outcome="evidence/leads.tsv of up to 10 qualified companies and send_queue drafts for fit>=4 with a public business email; outreach sent: 0.",
            verify="Each company has a public source URL; exclusions dropped; no send; run VERIFY.sh.",
            estimate=35,
            source="t1239u claude feed reserve",
            extra="Public pages only. This is consulting qualification, not an apply-auto ticket. Do not send.",
        ),
    ]
    for item in items:
        item.setdefault("keys", [])
        item.setdefault("category", "analysis")
        item.setdefault("kind", "economic")
        item.setdefault("area", "Income")
        item.setdefault("value", "B")
        item.setdefault("score", 3.5)
        item.setdefault("lane", "headless")
        item.setdefault("model", "claude")
    return [i for i in items if not theme_held(i.get("slug", ""))]



GENERATOR_THEMES = [
    ("remoteok-contract", "Scout a fresh dated slice of Remote OK contract AI and mobile buyer leads"),
    ("wwr-senior", "Qualify a fresh dated slice of We Work Remotely senior roles"),
    ("himalayas-staff", "Qualify a fresh dated slice of Himalayas staff engineer roles"),
    ("jobicy-fractional", "Scout a fresh dated slice of Jobicy fractional consulting leads"),
    ("betalist-mobile-gap", "Scout a fresh dated slice of BetaList no-mobile consulting leads"),
    ("ask-hn-buyer", "Scout a fresh dated slice of Ask HN buyer-intent leads"),
    ("devto-help-wanted", "Scout a fresh dated slice of DEV.to help-wanted consulting leads"),
    ("wellfound-funded", "Scout a fresh dated slice of recently funded Wellfound consulting leads"),
]


# t1765u: enforced theme holds (was advisory in PM-99484123229959082, T-99484123229959212179547114).
# A held theme is not minted or staged from the reserve catalog before its date (ET).
THEME_HOLD_UNTIL = {
    # key: (hold from, hold until exclusive)
    "ask-hn-buyer": (dt.date(2026, 11, 30), dt.date(2026, 12, 1)),  # wait for the December monthly HN threads
}


def theme_held(key_or_slug: str, now=None) -> bool:
    today = now_et(now).date()
    for key, (start, until) in THEME_HOLD_UNTIL.items():
        if key in (key_or_slug or "") and start <= today < until:
            return True
    return False


MAX_SLICE_SLOTS = 24  # unique dated slots per theme per day; each feed check only fills want_minutes


def _slice_inflight(have, day: str, queue=None, now=None) -> dict:
    """Per theme: today's slice slugs already staged minus today's terminal attempts for that theme.

    > 0 means a slice of that theme has not finished yet. Never raises; on error returns {} (old behavior).
    """
    try:
        rx = re.compile(r"^econ-scout-(?P<t>.+?)-consult-leads-slice-" + re.escape(day) + r"(?:-s\d+)?$")
        staged = {}
        for slug in have or ():
            m = rx.match(str(slug))
            if m:
                staged[m.group("t")] = staged.get(m.group("t"), 0) + 1
        if not staged or queue is None:
            return {}  # no attempt history to read: keep the old refill behavior
        done = {}
        if queue is not None:
            import decline_yield_gate as _dyg
            stats = _dyg.scout_theme_stats(queue, list(staged), hours=24, now=now)
            for k, evs in (stats.get("_recent") or {}).items():
                done[k] = sum(1 for ts, _st in evs if ts.strftime("%Y%m%d") == day)
        return {k: n - done.get(k, 0) for k, n in staged.items() if n - done.get(k, 0) > 0}
    except Exception:
        return {}


def mint_slices(have: set[str], want_minutes: int, now=None, queue=None) -> list[dict]:
    """Mint dated economic scout specs so the overnight window does not run dry.

    Slugs are econ-scout-<theme>-consult-leads-slice-YYYYMMDD for slot 0, then
    ...-slice-YYYYMMDD-s01, s02, ... unique per theme per day per slot. A later
    check can mint the next slots once earlier slugs are already staged, so the
    30-minute hook can refill after fast completions.

    t1760u: skip themes that recently finished EMPTY (scout_zero_yield_keys).
    """
    now = now_et(now)
    day = now.strftime("%Y%m%d")
    out = []
    running = 0
    have = set(have)
    blocked = set()
    if queue is not None:
        try:
            import decline_yield_gate as _dyg
            blocked = _dyg.scout_zero_yield_keys(queue, [k for k, _t in GENERATOR_THEMES], now=now)
        except Exception:
            blocked = set()
    # MO 2026-12-01: 80 of 104 EMPTY verdicts (Nov 30 8:30 PM to Dec 1 8:30 PM ET) were these
    # slices. The zero-yield gate only sees finished attempts, so one check could mint s00..sNN
    # for a theme and they all ran in parallel and all came back EMPTY (devto 4 in 4 min,
    # himalayas 4 in 3 min). Allow one unfinished slice per theme and one new slice per theme
    # per check, so each slice's result reaches the gate before the next one is minted.
    inflight = _slice_inflight(have, day, queue, now)
    minted_theme = set()
    for slot in range(MAX_SLICE_SLOTS):
        if running >= want_minutes:
            break
        for key, title in GENERATOR_THEMES:
            if running >= want_minutes:
                break
            if key in blocked or theme_held(key, now):
                continue
            if key in minted_theme or inflight.get(key, 0) > 0:
                continue
            slug = f"econ-scout-{key}-consult-leads-slice-{day}"
            if slot:
                slug = f"{slug}-s{slot:02d}"
            if slug in have or any(item["slug"] == slug for item in out):
                continue
            estimate = 30
            slot_note = (
                "first slice today" if slot == 0
                else f"slice s{slot:02d} today (next page, later date window, or a fresh company set)"
            )
            minted_theme.add(key)
            out.append(dict(
                slug=slug,
                title=title if slot == 0 else f"{title} ({slot_note})",
                purpose=(
                    "Run a dated, non-overlapping slice of this scout so Claude stays stocked until 06:00 ET. "
                    f"This is the {slot_note}. Use a different query page, date window, or company set than any "
                    "earlier ticket with the same theme."
                ),
                outcome=(
                    "evidence/leads.tsv or evidence/qualified.tsv with new rows not already in earlier tickets "
                    "of this theme; send_queue drafts only for fit>=4 with a public business email; outreach sent: 0."
                ),
                verify=(
                    "New rows are unique versus earlier evidence for this theme; URLs are live; "
                    "exclusions and Thursday hold respected; run VERIFY.sh."
                ),
                estimate=estimate,
                source=f"t1239u claude feed generator {day}",
                extra=(
                    "Mini execution only. Official ATS work is left for a later apply-auto ticket. "
                    "Do not send. Do not post. Do not promote SafeDose or Phantom."
                ),
                keys=[],
                category="analysis",
                kind="economic",
                area="Income",
                value="B",
                score=3.5,
                lane="headless",
                model="claude",
            ))
            running += estimate
            have.add(slug)
    return out



DECLINE_ROUNDS_PER_DAY = 3  # t1553u: max supply-decline rounds per theme per day

DECLINE_THEMES = (
    ("funding-news-careers", "Supply-decline Claude: funding-news Seed-Series C (last 30d) to careers-page Senior+ US-remote sourcing",
     "Scan public funding news from the last 30 days for Seed to Series C startups, claim each employer first with python3 ~/agent-queue/tools/source_coverage.py (drop names already claimed by a sibling), use the original issuer announcement date not a later index date, visit each careers page directly, and write evidence/qualified.tsv with US-remote Senior+ roles ($170K+ floor, no degree, no intro video, no address/phone required; exclude Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-11, FormerCo, PartnerCo, Person-01, Person-02)."),
    ("lead-discovery", "Supply-decline Claude: discover and qualify 10 fresh consulting buyer leads",
     "Find 10 fresh public buyer leads with live source URLs and public emails. Rotate sources: if HN Who is hiring slices are used up, switch to forum job boards (Indie Hackers, well-known public forums, GitHub discussions, Product Hunt maker comments) and read follow-ups before qualifying. Do not spend the round re-scanning exhausted HN months. Claim the source slice first so parallel rounds do not reuse it. Claim each lead URL with python3 ~/agent-queue/tools/source_coverage.py claim --kind lead before writing it to qualified.tsv, and recheck just before RESULT.md so concurrent rounds do not reuse the same forum or WordPress leads. On python.org/jobs, read mailto hrefs (addresses may be split with span tags). Fit filter (Nov 26 2026): US or English-speaking buyers only (US, Canada, UK, Ireland, Australia, New Zealand); no EU or other public tenders (TED, national procurement portals), no non-English bids; add a country column. Exclude FormerCo, PartnerCo, Person-01, Person-02, Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-11."),
    ("job-discovery", "Supply-decline Claude: discover fresh US-remote Senior+ roles ($170K+, no degree/address/phone/video)",
     "Probe fresh public ATS boards for Senior+ US-remote roles ($170K+ floor, no degree, no intro video, no required home address, no excluded companies). Filter employers already covered or claimed by prior same-day rounds before fetching forms, and recheck coverage before writing evidence/qualified.tsv. If a public Workable widget returns HTTP 429, record that board as unverified and continue on other public ATS feeds. If a Rippling form shows Turnstile, do not bypass it; route it to the screen backlog. If a Workday apply route requires an account before screening fields are visible, skip headless submit and note the account gate."),
    ("conversion-analysis", "Supply-decline Claude: analyze job apply blockers and outreach conversion bottlenecks",
     "Inspect form-blockers.tsv, sent-ledger.tsv, offered_slots.tsv, and apply results to rank conversion bottlenecks in evidence/qualified.tsv."),
    ("product-improve-vouch", "Supply-decline Claude: inspect Vouch UX, tests, and conversion gaps (no merge, no promo)",
     "Audit rodneyg/vouch repo and live checks, propose concrete test/bug fixes in evidence/qualified.tsv and patch notes; no merge, no promotion."),
    ("product-improve-safedose-phantom", "Supply-decline Claude: inspect SafeDose and Phantom tests and bugs (no merge, no promo)",
     "Audit rodneyg/SafeDose and rodneyg/Phantom test gaps and real bugs in evidence/qualified.tsv; no merge, NEVER promote SafeDose or Phantom."),
    ("independent-verification", "Supply-decline Claude: independently verify 5 recently completed Mini tasks",
     "Audit 5 recent completed ~/T-* tasks for VERIFY.sh integrity, non-empty artifacts, and zero dashes; write evidence/qualified.tsv."),
    ("creative-networking", "Supply-decline Claude: creative networking with named Tier 1 leaders (draft only, no sends)",
     "Identify 5 named Tier 1 leaders (founders, CTOs, VPs, investors' portfolio CTOs) relevant to Rodney's AI and mobile work. Verify each title from a source URL, reserve each person with source_coverage.py reserve --kind person, find a genuine angle (recent post, talk, podcast, shared community, open problem they named) and draft a short note per person with a .meta.json (recipient name, title, title_source_url, offer, facts with url) that passes python3 ~/agent-queue/tools/copy_gate.py check. Score each with copy_gate.py target. Write evidence/qualified.tsv. Do not send and do not stage to the send queue during the Thanksgiving blackout (Thu Nov 26 to Sun Nov 29)."),
    ("independent-income", "Supply-decline Claude: high-margin independent income offers with named buyers (no sends, no posts)",
     "Find high-margin independent income: productized reviews or audits, fixed-fee builds, paid advisory, marketplace briefs with a named budget owner and buyer evidence from the last 14 days. Reserve each company with source_coverage.py reserve --kind company, record findings, and write evidence/qualified.tsv with company, buyer name, title, title_source_url, offer, price_usd, deliverable, timeframe and copy_gate.py target score. Favor offers of $2,500 or more and recurring work. No sends, no public posts, no purchases."),
    ("acquisition-research", "Supply-decline Claude: competitive pricing and acquisition prep for Vouch and ScreenHawk",
     "Research competitor tiers and directory/onboarding conversion readiness for Vouch and ScreenHawk in evidence/qualified.tsv; no posts, no sends."),
)


def _supply_decline_catalog(have: set[str], want_minutes: int, now=None, themes=None, queue=None) -> list[dict]:
    """Generate fresh non-duplicate economic Claude work across all 7 categories when standard slices are exhausted."""
    # PM-098: skip themes whose recent rounds verified almost nothing (decline_yield_gate.py).
    try:
        import decline_yield_gate as _dyg
        zero = _dyg.zero_yield_keys(queue, [k for k, _t, _g in DECLINE_THEMES]) if queue is not None else set()
    except Exception:  # noqa: BLE001
        zero = set()
    # Nov 26 2026 review: skip discovery themes whose pathway already holds > 2 business days of unexecuted backlog.
    try:
        import supply_gate as _sg
        gated = _sg.closed_themes(queue, [k for k, _t, _g in DECLINE_THEMES]) if queue is not None else set()
        for _k in sorted(gated - zero):
            _sg.log_skip(queue, "claude-feed", _k, _sg.closed(queue, _sg.THEME_PATHWAY.get(_k))[1])
        zero = set(zero) | gated
    except Exception:  # noqa: BLE001
        pass
    now = now_et(now)
    day = now.strftime("%Y%m%d")
    out = []
    running = 0
    have = set(have)
    # t1553u (Nov 26 2026): no repetitive filler. Cap rounds per theme per day; today's rounds already
    # minted (ready, next-queue, done, parked, held, canceled) count toward it.
    # Override with DECLINE_ROUNDS_PER_DAY (0 disables the cap).
    try:
        cap = int(os.environ.get("DECLINE_ROUNDS_PER_DAY", str(DECLINE_ROUNDS_PER_DAY)))
    except ValueError:
        cap = DECLINE_ROUNDS_PER_DAY
    minted = {key: 0 for key, _t, _g in DECLINE_THEMES}
    seen = set(have)
    if queue is not None:
        for _sub in ("parked", "held", "canceled"):
            try:
                seen |= {slug_of(x.name) for x in (Path(queue) / _sub).iterdir() if x.is_dir()}
            except OSError:
                pass
    for _slug in seen:
        for key in minted:
            if _slug.startswith(f"econ-decline-claude-{key}-{day}-r"):
                minted[key] += 1
    if cap > 0:
        zero = set(zero) | {k for k, n in minted.items() if n >= cap}
    # t1392u: each theme advances its own round counter. Lockstep rounds made a new theme (r01) win every
    # slot until it caught up with themes already at r80, starving job, lead and funding discovery.
    cursor = {key: 1 for key, _t, _g in DECLINE_THEMES}
    for _pass in range(1, 500):
        if running >= want_minutes:
            break
        for key, title, goal in DECLINE_THEMES:
            if themes is not None and key not in themes:
                continue
            if key in zero:
                continue
            if running >= want_minutes:
                break
            round_n = cursor[key]
            while round_n < 500 and f"econ-decline-claude-{key}-{day}-r{round_n:02d}" in have:
                round_n += 1
            cursor[key] = round_n + 1
            slug = f"econ-decline-claude-{key}-{day}-r{round_n:02d}"
            if round_n >= 500 or slug in have or any(item["slug"] == slug for item in out):
                continue
            if cap > 0 and minted[key] >= cap:
                continue
            minted[key] += 1
            estimate = 30
            out.append(dict(
                slug=slug,
                title=f"{title} (r{round_n:02d})",
                purpose=f"{goal} Round r{round_n:02d}: cover a fresh slice not repeated from earlier tickets.",
                outcome="evidence/qualified.tsv (or evidence/leads.tsv) with verified unique rows; outreach_sent=0; no public posts.",
                verify="Verified URLs and unique findings; exclusions and holiday rules respected; run VERIFY.sh.",
                estimate=estimate,
                source=f"cos90 claude supply-decline {day}",
                extra="Mini execution only. No sends, no public posts, no purchases, no SafeDose/Phantom promotion.",
                keys=[],
                category="analysis",
                kind="economic",
                area="Income",
                value="B",
                score=3.8,
                lane="headless",
                model="claude",
            ))
            running += estimate
            have.add(slug)
    return out


# t1392u items 4 and 6: exploration diversity and a weighted work mix in refill.
STREAM_OF_THEME = {"creative-networking": "networking", "independent-income": "independent-income"}
MIN_STREAM_SHARE = {"networking": 0.2, "independent-income": 0.2}  # guaranteed share of staged minutes
UNEXPLORED_SHARE = 0.25  # share of staged minutes reserved for themes unexplored in the last 7 days
DIVERSITY_DAYS = 7
_THEME_RES = (
    re.compile(r"^econ-decline-claude-(?P<t>.+?)-(?P<d>\d{8})-r\d+$"),
    re.compile(r"^econ-scout-(?P<t>.+?)-consult-leads-slice-(?P<d>\d{8})(?:-s\d+)?$"),
)


def theme_of(slug: str):
    for rx in _THEME_RES:
        m = rx.match(slug or "")
        if m:
            return m.group("t"), m.group("d")
    return None, None


def theme_counts(have, now=None, days: int = DIVERSITY_DAYS) -> dict:
    now = now_et(now)
    floor = (now - dt.timedelta(days=days)).strftime("%Y%m%d")
    out: dict = {}
    for slug in have:
        theme, day = theme_of(slug)
        if theme and day and day >= floor:
            out[theme] = out.get(theme, 0) + 1
    return out


def diversity_score(item: dict, counts: dict, source_counts: dict | None = None) -> float:
    """Higher is better: the item's own score, minus a log penalty for themes and sources covered in the
    last 7 days, plus a bonus when the theme is unexplored."""
    import math
    theme, _ = theme_of(item.get("slug") or "")
    base = float(item.get("score") or 3.5)
    if not theme:
        return base
    n = int(counts.get(theme, 0))
    score = base - 0.6 * math.log1p(n) + (1.0 if n == 0 else 0.0)
    if source_counts:
        sk = re.sub(r"[^a-z0-9]+", "", theme.lower())
        score -= 0.3 * math.log1p(int(source_counts.get(sk, 0)))
    return round(score, 3)


def ready_stream_minutes(queue) -> dict:
    """Minutes of guaranteed-stream work already waiting in ready/ or next-queue/ (not yet run)."""
    out: dict = {}
    for sub in ("ready", "next-queue"):
        root = Path(queue) / sub
        if not root.is_dir():
            continue
        for folder in root.iterdir():
            if not folder.is_dir():
                continue
            stream = STREAM_OF_THEME.get(theme_of(slug_of(folder.name))[0] or "")
            if stream:
                out[stream] = out.get(stream, 0) + estimate_min(folder)
    return out


def diversify(pending: list, have, need_minutes: int, now=None, source_counts: dict | None = None,
              stocked: dict | None = None) -> list:
    """Order pending work so staging (which stops at need_minutes) keeps guaranteed networking and
    independent-income slots, a share for unexplored themes, then verified follow-ups, then the rest by
    diversity score. Never drops items; only reorders."""
    counts = theme_counts(have, now)
    need = max(int(need_minutes or 0), 1)
    est = lambda it: int(it.get("estimate") or 30)
    used = set()
    first, unexplored, head, rest = [], [], [], []
    for stream, share in MIN_STREAM_SHARE.items():
        room = share * need - int((stocked or {}).get(stream, 0))
        for it in pending:
            theme, _ = theme_of(it.get("slug") or "")
            if id(it) in used or STREAM_OF_THEME.get(theme or "") != stream or room <= 0:
                continue
            first.append(it); used.add(id(it)); room -= est(it)
    room = UNEXPLORED_SHARE * need
    for it in sorted(pending, key=lambda x: -diversity_score(x, counts, source_counts)):
        theme, _ = theme_of(it.get("slug") or "")
        if id(it) in used or not theme or counts.get(theme, 0) or room <= 0:
            continue
        unexplored.append(it); used.add(id(it)); room -= est(it)
    for it in pending:
        if id(it) in used:
            continue
        (rest if theme_of(it.get("slug") or "")[0] else head).append(it)
    rest.sort(key=lambda x: -diversity_score(x, counts, source_counts))
    return first + unexplored + head + rest


def _source_counts(queue) -> dict:
    try:
        import source_coverage as sc
        return sc.recent_coverage(Path(queue), days=DIVERSITY_DAYS).get("sources") or {}
    except Exception:  # noqa: BLE001
        return {}


def slug_of(name: str) -> str:
    m = T_RE.match(name)
    return m.group(2) if m else name


def existing_slugs(queue: Path, home: Path | None = None) -> set[str]:
    slugs: set[str] = set()
    roots = [Path(queue) / "ready", Path(queue) / "next-queue", Path(queue) / "completed"]
    if home is not None:
        roots.append(Path(home))
    else:
        roots.append(Path.home())
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            if path.is_dir() and path.name.startswith(("T-", "OS-")):
                slugs.add(slug_of(path.name))
    return slugs


def _not_before_ok(folder: Path, now=None) -> bool:
    nb_path = Path(folder) / "NOT_BEFORE"
    if not nb_path.is_file():
        return True
    try:
        nb = nb_path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return True
    if not nb:
        return True
    if now is None and os.environ.get("AQ_NOW"):
        now = dt.datetime.fromisoformat(os.environ["AQ_NOW"])
    return nb <= now_et(now).strftime("%Y-%m-%d %H:%M")


def eligible_econ_folders(queue: Path):
    import claude_window_supervisor as supervisor
    import value_tier

    pool = supervisor.discover(Path(queue), set())
    return [folder for folder in pool if value_tier.is_economic(folder) and _not_before_ok(folder)]


def estimate_min(folder: Path, default: int = 30) -> int:
    path = Path(folder) / "ESTIMATE_MIN"
    try:
        return int((path.read_text() if path.exists() else str(default)).strip() or default)
    except (TypeError, ValueError, OSError):
        return default


def ready_minutes(queue: Path) -> tuple[int, list]:
    folders = eligible_econ_folders(queue)
    return sum(estimate_min(f) for f in folders), folders


def in_feed_window(now: dt.datetime) -> bool:
    """Feed from evening through 06:00 ET; stop once 06:00 lands."""
    now = now_et(now)
    return now.hour >= 20 or now.hour < CUTOFF_HOUR


WINDOW_ROOT = ("projects", "claude-onboarding")
WINDOW_LOG_FRESH_SEC = 15 * 60


def live_window(queue: Path, now=None):
    """t1287u: a daytime Claude window is live when a window-*/START.txt has not reached stop_launch_planned and its
    supervisor.log moved in the last 15 min. 09:30 Nov 25: the 08:50 window ran with ready_econ 0 because the feed
    only stocked 20:00-06:00, so Claude burned its window on maintenance while economic work sat unstaged."""
    now = now_et(now)
    root = Path(queue).joinpath(*WINDOW_ROOT)
    try:
        wins = sorted(root.glob("window-*/START.txt"))[-4:]
    except OSError:
        return None
    for start in reversed(wins):
        try:
            text = start.read_text(errors="replace")
            m = re.search(r"(?m)^stop_launch_planned=(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)", text)
            log = start.parent / "supervisor.log"
            if not m or not log.exists():
                continue
            fmt = "%Y-%m-%d %H:%M:%S" if m.group(1).count(":") == 2 else "%Y-%m-%d %H:%M"
            stop = dt.datetime.strptime(m.group(1), fmt).replace(tzinfo=ET)
            if now < stop and now.timestamp() - log.stat().st_mtime < WINDOW_LOG_FRESH_SEC:
                return start.parent
        except (OSError, ValueError):
            continue
    return None


def feed_open(queue: Path, now=None) -> bool:
    """Overnight window, or any live daytime Claude window (t1287u)."""
    return in_feed_window(now) or live_window(queue, now) is not None


FOLLOWUP_MAX_TRIES = 2


def opportunity_followups(queue: Path, have: set, now=None, home=None):
    """t1287u: after 192 scout slices exhausted all 8 themes, advance actual qualified leads instead of minting
    more near-duplicate scouts. Derives work from existing evidence + send queue/ledger (COS-77 executes)."""
    import econ_stage_ledger as ledger
    rows = ledger.build(Path(queue), home=home, now=now)
    ledger.write(Path(queue), rows, now=now)
    # Opportunities already handed to a follow-up ticket (any state) are not handed out again.
    # t1909u (Dec 2 2026): an id stays taken while its ticket is open (no RESULT.md, touched in the last 24 h) or
    # once a finished ticket's evidence/qualified.tsv accounted for it. A ticket that ended or was abandoned without
    # a row for the id used to retire that lead forever (19 qualified leads were never verified); such ids are handed
    # out again, at most FOLLOWUP_MAX_TRIES times in total.
    taken, tries = set(), {}
    stale_before = time.time() - 24 * 3600
    for root in (Path(queue) / "ready", Path(queue) / "next-queue", Path(home) if home else Path.home()):
        for t in (root.glob("T-*-econ-advance-verified-leads-*/TASK.md") if root.is_dir() else []):
            try:
                ids = set(re.findall(r"opportunity ([0-9a-f]{10})", t.read_text(errors="replace")))
                done = (t.parent / "RESULT.md").exists()
                if not done and t.parent.stat().st_mtime >= stale_before:
                    taken |= ids
                    continue
                q_tsv = t.parent / "evidence" / "qualified.tsv"
                accounted = set(re.findall(r"(?m)^([0-9a-f]{10})\t", q_tsv.read_text(errors="replace"))) if q_tsv.exists() else set()
            except OSError:
                continue
            taken |= ids & accounted
            for i in ids - accounted:
                tries[i] = tries.get(i, 0) + 1
    taken |= {i for i, n in tries.items() if n >= FOLLOWUP_MAX_TRIES}
    need = [r for r in rows if r["stage"] == "qualified" and r["owner"] == "claude-window" and r["opp_id"] not in taken]
    out = []
    for i in range(0, len(need), 5):
        batch = need[i:i+5]
        keys = ",".join(r["opp_id"] for r in batch)
        import hashlib
        slug = "econ-advance-verified-leads-" + hashlib.sha1(keys.encode()).hexdigest()[:10]
        if slug in have:
            continue
        lines = [f"- {r['name']} | opportunity {r['opp_id']} | existing candidate {r['email'] or '(none)'} | {r['url']} | evidence {r['evidence']}" for r in batch]
        out.append(dict(slug=slug, title="Advance five qualified economic leads to verified business contacts",
            purpose="Advance real existing qualified opportunities, not another discovery sweep. For each supplied lead verify the buyer need remains current, find an official publicly published business email and its source URL, or mark no-public-email. Never guess.\n" + "\n".join(lines),
            outcome="evidence/qualified.tsv with one row per supplied opportunity (opp_id, company, fit, business_email, email_source_url, url, decision, next_action). Use fit>=4 only with current buyer evidence. No drafts or external writes. COS-77 owns execution.",
            verify="Check all supplied opportunity ids accounted for, published emails exactly match their cited official source pages, no exclusions, outreach_sent=0. Run VERIFY.sh.",
            estimate=30, source="t1287u economic stage ledger (existing scout evidence + send-queue.tsv + sent-ledger.tsv)",
            extra="Read only. Never send, post, apply, purchase or create app drafts. Write evidence in this task only. Email source URL required for every verified contact.",
            keys=[], category="analysis", kind="economic", area="Income", value="B", score=4.5, lane="headless", model="claude"))
    return out


def _specs_for(items: list[dict]):
    import overnight_topup as topup

    specs = []
    for item in items:
        extra = (item.get("extra") or "") + "\n\n" + RULES
        specs.append(
            topup._spec(
                slug=item["slug"],
                title=item["title"],
                purpose=item["purpose"],
                outcome=item["outcome"],
                verify=item["verify"],
                estimate=int(item["estimate"]),
                keys=item.get("keys") or [],
                source=item.get("source") or "claude_feed.py",
                extra=extra,
                category=item.get("category") or "analysis",
                lane="headless",
                model=item.get("model") or "claude",
                area=item.get("area") or "Income",
                value=item.get("value") or "B",
                score=float(item.get("score") or 3.5),
                kind=item.get("kind") or "economic",
            )
        )
    return specs



def write_pending_board_rows(queue: Path, staged: list, when=None) -> Path | None:
    if not staged:
        return None
    when = now_et(when)
    nxt = Path(queue) / "next-queue"
    nxt.mkdir(parents=True, exist_ok=True)
    stamp = when.strftime("%Y%m%d-%H%M")
    path = nxt / f"pending-board-rows-{stamp}-claude-feed.tsv"
    lines = ["ID\tLinear ID\tTitle\tDescription / acceptance criteria\tProduct/Area\tStatus\tAgent\tSent to agent\tDone at\tTurnaround"]
    for row in staged:
        tid = row.get("id") or ""
        title = row.get("title") or row.get("slug") or ""
        slug = row.get("slug") or ""
        desc = f"See TASK.md in ready/{tid}-{slug}" if tid and slug else "See TASK.md"
        sent = when.strftime("%Y-%m-%d %H:%M ET")
        lines.append(f"{tid}\t\t{title}\t{desc}\tIncome\tReady\tClaude (Mini)\t{sent}\t\t")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _stage(queue: Path, specs: list[dict], want_minutes: int, log, dry_run: bool, when):
    """Stage like overnight_topup, but never skip because Codex is held."""
    import overnight_topup as topup

    # These tickets are for the Claude window. Temporarily treat Codex as free
    # so a Codex pause cannot starve Claude of Mini work.
    held = topup._codex_held
    topup._codex_held = lambda _q: False
    try:
        staged = topup.stage_specs(
            Path(queue),
            specs,
            want_minutes=want_minutes,
            log=log,
            dry_run=dry_run,
            when=when,
        )
    finally:
        topup._codex_held = held
    # Point VERIFY.sh at the standing independent-check script when lint left the default.
    if not dry_run:
        for row in staged:
            folder = row.get("folder")
            if not folder:
                continue
            verify = Path(folder) / "VERIFY.sh"
            try:
                text = verify.read_text() if verify.exists() else ""
            except OSError:
                text = ""
            if "How we verified" not in text:
                topup.write_text(verify, STANDING_VERIFY, executable=True)
    return staged


def _noop_log(*_a, **_k):
    return None


def _log(log, key, event, detail=""):
    if not log:
        return
    try:
        log(key, event, detail)
    except Exception:
        pass


def check(queue, now=None, force=False, dry_run=False, log=None, floor=FLOOR_MIN, want=WANT_MIN, home=None):
    queue = Path(queue)
    now = now_et(now)
    log = log or _noop_log
    minutes, folders = ready_minutes(queue)
    rec = {
        "ts": now.isoformat(),
        "ready_econ_min": minutes,
        "ready_econ_count": len(folders),
        "floor": floor,
        "want": want,
        "in_window": feed_open(queue, now),
        "staged": [],
        "promoted": 0,
    }
    if not force and not rec["in_window"]:
        rec["action"] = "outside-window"
        return rec
    if not force and minutes >= floor:
        rec["action"] = "stocked"
        return rec
    have = existing_slugs(queue, home=home)
    pending = opportunity_followups(queue, have, now=now, home=home)
    pending.extend(item for item in catalog() if item["slug"] not in have)
    rec["catalog_left"] = len(pending)
    need = max(want - minutes, 0) or (want if force and minutes >= floor else 0)
    if force and minutes >= floor and need == 0:
        need = want
    pending_min = sum(int(item.get("estimate") or 30) for item in pending)
    if pending_min < need:
        minted = mint_slices(have | {item["slug"] for item in pending}, need - pending_min, now=now, queue=queue)
        pending.extend(minted)
        rec["minted"] = [item["slug"] for item in minted]
        rec["catalog_left"] = len(pending)
    pending_min = sum(int(item.get("estimate") or 30) for item in pending)
    if pending_min < need:
        decline_items = _supply_decline_catalog(have | {item["slug"] for item in pending}, need - pending_min, now=now, queue=queue)
        pending.extend(decline_items)
        rec["decline_fallback"] = [item["slug"] for item in decline_items]
        rec["catalog_left"] = len(pending)
    if not pending:
        rec["action"] = "catalog-exhausted"
        _log(log, "watchdog", "claude-feed-exhausted", "no unused economic Claude specs left")
        return rec
    # t1392u: guarantee networking and independent-income slots, then order by exploration diversity.
    taken = have | {item["slug"] for item in pending}
    stocked = ready_stream_minutes(queue)
    for stream, share in MIN_STREAM_SHARE.items():
        want_m = int(share * max(need, 30)) - stocked.get(stream, 0)
        have_m = sum(int(it.get("estimate") or 30) for it in pending
                     if STREAM_OF_THEME.get(theme_of(it.get("slug") or "")[0] or "") == stream)
        if have_m < want_m:
            keys = [k for k, v in STREAM_OF_THEME.items() if v == stream]
            extra_items = _supply_decline_catalog(taken, want_m - have_m, now=now, themes=keys, queue=queue)
            pending.extend(extra_items)
            taken |= {it["slug"] for it in extra_items}
    pending = diversify(pending, have, need, now=now, source_counts=_source_counts(queue), stocked=stocked)
    rec["mix_order"] = [item["slug"] for item in pending[:12]]
    specs = _specs_for(pending)
    staged = _stage(queue, specs, need, log, dry_run, now)
    rec["staged"] = [
        {"id": row.get("id"), "slug": row.get("slug"), "estimate": row.get("estimate")}
        for row in staged
    ]
    rec["staged_min"] = sum(int(row.get("estimate") or 0) for row in staged)
    rec["action"] = "staged" if staged else "nothing-staged"
    if staged and not dry_run:
        import overnight_topup as topup

        promo = topup.promote_staged(queue, log, dry_run=False, staged=staged)
        rec["promoted"] = int(promo.get("promoted") or 0)
        rec["promote"] = promo
        try:
            rec["board_rows"] = str(write_pending_board_rows(queue, staged, when=now) or "")
        except Exception as exc:  # noqa: BLE001
            rec["board_rows_error"] = f"{type(exc).__name__}: {exc}"[:200]
    minutes_after, folders_after = ready_minutes(queue)
    rec["ready_econ_min_after"] = minutes_after
    rec["ready_econ_count_after"] = len(folders_after)
    _log(
        log,
        "watchdog",
        "claude-feed",
        f"action={rec['action']} before={minutes} after={rec.get('ready_econ_min_after', minutes)} staged={len(staged)}",
    )
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    if args.status:
        minutes, folders = ready_minutes(q)
        print(json.dumps({
            "ready_econ_min": minutes,
            "ready_econ_count": len(folders),
            "in_window": feed_open(q, now_et()),
            "live_window": str(live_window(q) or ""),
            "slugs": [p.name for p in folders],
        }, indent=2))
        return 0
    rec = check(q, force=args.force, dry_run=args.dry_run)
    print(json.dumps(rec, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
