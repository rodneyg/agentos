#!/usr/bin/env python3
"""Economic supply guard (Rodney t1167u, Nov 23 2026 10:44 PM ET).

"Tonight must prove continuous economic work generation." At 10:10 PM the top-up projected ~1 hour of work
because every known discovery source was exhausted. This module:
  1. Counts only economic tickets an available runner can execute NOW (ready/, eligible, economic by
     value_tier, and allowed by the Codex budget/pace gate for Codex lanes), by lane, plus the non-Codex
     Dots/Instinct apply backlogs.
  2. Measures verified economic progress since the last check (verified economic tickets finished,
     sent-ledger rows, new apply-backlog roles, new buyer-intent and funded-company leads) and compares
     it with a plan (state/econ-plan.json, defaults below).
  3. When executable economic work falls under the floor, or progress falls under plan while there is
     capacity, rotates to the next untried strategy in STRATEGIES (zero-model feeds run in-process; scout
     strategies stage one economic Codex ticket), and records the cause in funnels/econ-supply.tsv.
Zero model calls. Works without Grok or Gemini. Never sends, never applies, never touches Chrome.
Called from headless_guard (rate-limited to every 30 min) and printed in build_monitor_brief (1 AM/5 AM checks).
Usage: python3 tools/econ_supply.py [--queue Q] [--status] [--force] [--run STRATEGY_ID] [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import re
import sys
import time
import urllib.parse

try:  # t1459u: job posting window comes from config/policy_rules.json job_campaign
    sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parent))
    import job_rules as _job_rules
    _JOB_WINDOW = _job_rules.window_phrase()
except Exception:  # noqa: BLE001
    _JOB_WINDOW = "3 months"
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
ET = dt.timezone(dt.timedelta(hours=-5))
UA_FEED = "Feedly/1.0 (+http://www.feedly.com/fetcher.html)"
CHECK_EVERY_SEC = 30 * 60
PLAN_DEFAULT = {
    "floor_exec_min": 180,          # executable economic minutes that must exist at every check (3 h)
    "progress_per_hour": 2.0,       # verified economic outputs per hour while capacity is free
    "feed_cooldown_h": 6.0,
    "scout_cooldown_h": 20.0,
}
CODEX_LANES = ("headless", "screen", "browser-parallel", "cloud")

# Ordered rotation. Each entry: id, family, kind (feed = zero-model code here; scout = one economic Codex ticket).
STRATEGIES = [
    {"id": "ES-FUNDED-ATS", "family": "employment+consulting", "kind": "feed",
     "what": "companies that just raised (Google News funding RSS, TechCrunch venture, hnrss) -> their public "
             "Greenhouse/Ashby/Lever/Workable/SmartRecruiters/Recruitee boards; roles go through apply_stager filters; "
             "companies logged as consulting leads"},
    {"id": "ES-WORKABLE-SEARCH", "family": "employment", "kind": "feed",
     "what": "Workable public job search (US remote, senior engineer queries), a less-used ATS not swept before"},
    {"id": "ES-BSKY-BUYER", "family": "buyer-demand", "kind": "feed",
     "what": "Bluesky public post search for first-person buyer-intent asks (need a developer / app built), scams dropped"},
    {"id": "ES-ASHBY-FRESH", "family": "employment", "kind": "feed", "cooldown_h": 1.5,
     "what": "known Ashby boards (ats-companies + sweep list), a rotating slice per run, postings published in the last "
             "24 h and never seen before"},
    {"id": "ES-GH-FRESH", "family": "employment", "kind": "feed", "cooldown_h": 6.0,
     "what": "known Greenhouse boards, a rotating slice per run, first_published in the last 24 h, never seen before"},
    {"id": "ES-FUNDED-OTHER-ATS", "family": "employment", "kind": "feed", "cooldown_h": 1.5,
     "what": "companies in funnels/funded-companies.tsv probed on SmartRecruiters, Recruitee and Lever with more slug "
             "variants; only companies not yet probed on those systems"},
    {"id": "ES-FUNDED-CONSULT", "family": "consulting", "kind": "scout",
     "slug": "econ-scout-funded-company-consulting-leads",
     "title": "Qualify recently funded companies as consulting buyers and stage first-touch outreach",
     "work": "Read ~/agent-queue/funnels/funded-companies.tsv (rows added in the last 72 h). For up to 15 companies that "
             "fit Rodney's consulting offer (AI agents, LLM features, iOS/React Native apps, full-stack MVPs), confirm on the "
             "company site that they are building product and likely short on engineering capacity (open eng roles, "
             "launch announcements). Find one public business contact (founder or CTO, from the company site, press "
             "release or public profile; never guess an address). Write qualified.tsv (company, url, raise, need, "
             "contact_name, contact_source_url, contact_email_if_public, fit_score 1-5, angle). For fit_score >= 4 with a "
             "public business email, write a 3 to 5 sentence first-touch draft in drafts.tsv (no links except Rodney's "
             "site, no em or en dashes) and stage it ONLY through tools/send_queue.py, which enforces suppression, caps and "
             "exclusions. Never Person-02, Person-01, FormerCo, PartnerCo, Company-04, or any company in an active "
             "interview thread."},
    {"id": "ES-CONTRACT-POSTS", "family": "consulting", "kind": "scout",
     "slug": "econ-scout-contract-fractional-ai-mobile-leads",
     "title": "Find companies posting contract or fractional AI or mobile engineer roles and qualify them as consulting buyers",
     "work": "Search public job boards and ATS pages (Wellfound, Workable, Greenhouse, Lever, Ashby, company careers pages, "
             "Contra and Braintrust public listings) for postings dated within 21 days that say contract, contractor, "
             "fractional, freelance or part-time for AI/LLM, iOS, React Native or full-stack work, US or remote. Skip "
             "staffing agencies that hide the client, crypto, unpaid, equity-only. Write leads.tsv (company, posting_url, "
             "posted_date, scope, rate_if_shown, contact_or_apply_path, fit_score 1-5). For fit_score >= 4 draft a short "
             "proposal note in drafts.tsv. Applying through a posting form is not allowed here: list it for Rodney in "
             "needs-rodney.tsv with the exact questions instead."},
    {"id": "ES-AGENCY-SUBCONTRACT", "family": "consulting", "kind": "scout",
     "slug": "econ-scout-agency-subcontract-partnership-leads",
     "title": "Find software agencies that hire white-label or subcontract AI and mobile developers",
     "work": "Find 15 US software or design agencies (Clutch, GoodFirms, agency sites, partner pages) that publicly say "
             "they use subcontractors, white-label partners or a bench of freelance developers for AI, iOS or React Native "
             "work. Record agency, url, evidence_url (the page that says they subcontract), size, contact path "
             "(partner form or public business email), fit_score 1-5 in leads.tsv. Draft a short partnership note for "
             "fit_score >= 4 in drafts.tsv. Stage email drafts only through tools/send_queue.py; partner FORMS go to "
             "needs-rodney.tsv (no form submission)."},
    {"id": "ES-RFP-BOARDS", "family": "consulting", "kind": "scout",
     "slug": "econ-scout-rfp-bid-board-opportunities",
     "title": "Find open public RFPs and bids for small software, app or AI work",
     "work": "Search public procurement and RFP boards (state and city procurement portals, school districts, nonprofit "
             "RFP lists, RFPDB-style aggregators, SAM.gov public search pages) for OPEN solicitations under about $150K "
             "for app development, website or web app builds, AI or automation pilots, with a due date after Nov 30 "
             "2026. Skip ones requiring on-site work outside the US, security clearances or registration fees. Write "
             "rfps.tsv (issuer, title, url, due_date, budget_if_shown, requirements, eligibility_notes, fit_score 1-5). No "
             "registrations or submissions: for fit_score >= 4 add one needs-rodney.tsv row naming what a bid needs."},
    {"id": "ES-PODCAST-SPONSORS", "family": "sponsorship", "kind": "scout",
     "slug": "econ-scout-podcast-sponsor-leads",
     "title": "Find brands that sponsor AI, startup and developer podcasts as sponsor leads for Rodney's podcast",
     "work": "From public show notes and episode pages of 10 AI, startup or developer podcasts with similar audiences, list "
             "the brands that sponsored episodes in the last 90 days. Keep brands that run sponsorship or partnership "
             "programs with a public contact path (partnerships page, sponsor form, public business email). Write "
             "sponsors.tsv (brand, podcast_seen_on, episode_url, sponsor_page_or_contact, fit_score 1-5). Draft a short "
             "sponsorship pitch for fit_score >= 4 in drafts.tsv. Email drafts only through tools/send_queue.py; forms "
             "go to needs-rodney.tsv."},
    {"id": "ES-AFFILIATE-PARTNER", "family": "partnerships", "kind": "scout",
     "slug": "econ-scout-partnership-affiliate-programs",
     "title": "Find partner, integration-marketplace and affiliate programs that fit Vouch and Rodney's consulting",
     "work": "List 15 free-to-join partner, integration marketplace, referral or affiliate programs that fit Vouch or "
             "Rodney's AI consulting (dev tool referral programs, agency partner programs at AI and app platforms, "
             "marketplace listings). Record program, url, cost (must be free), payout or benefit, requirements, "
             "application_path, fit_score 1-5 in programs.tsv. No sign-ups or form submissions: add the top 5 to "
             "needs-rodney.tsv with what each application asks. Do not promote SafeDose or Phantom."},
    {"id": "ES-VOUCH-COMMUNITIES", "family": "distribution", "kind": "scout",
     "slug": "econ-scout-vouch-community-distribution-leads",
     "title": "Find communities and directories where likely Vouch users gather, with listing rules",
     "work": "Vouch is the product confirmed working (Product Hunt launch Nov 24). Find 15 directories, newsletters and "
             "communities where its likely users gather that are NOT already in ~/agent-queue/distribution-log.tsv or "
             "distribution-channels-50.md. Record channel, url, audience, self-promo rules, submission path, cost (free "
             "only), fit_score 1-5 in channels.tsv, and draft the listing text for the top 5 in drafts.tsv. Do not post or "
             "submit anything public; no SafeDose, Phantom or ScreenHawk promotion."},
]
# t1224u (Nov 24 2026 7:53 PM ET): materially different discovery strategies so a supply collapse rotates into
# sources that have never run, instead of rerunning exhausted feeds. Each stages one 30-min economic ticket.
SCOUT_RULES = ("\n\nRules: read-only research on public pages; no sign-ins, no account creation, no captchas, no "
               "purchases, no posting, no sending (drafts only, staged through tools/send_queue.py where outreach is "
               "allowed). Skip Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, FormerCo, "
               "PartnerCo, Person-02, Person-01. Jobs must be US remote, Senior or above, $150K+ (contract roles: about $75/hr or more) when pay is "
               "shown, no degree requirement, no intro video. No em or en dashes in drafts. Outreach voice (Rodney, t1415u, from the Person-33 anecdote): open with the concrete reason for writing, in Rodney's plain voice, short and specific, no compliments. Never open with 'your post on X caught my eye', 'I came across your', 'I was impressed by' or 'I hope this finds you well', never summarize the recipient's own content back to them, and never send a job ask to an individual engineer at a company Rodney applied to (recruiters and hiring managers for a stated open role only). Check each draft with python3 ~/agent-queue/tools/copy_gate.py spam --body-file FILE. VERIFY: RESULT.md with "
               "STATUS, counts, and a TSV in evidence/ where every row has a live evidence URL checked today. In "
               "RESULT.md add one line per qualified item as 'Opportunity: <url> | <why it fits> | <date seen>' so "
               "the harvest strategy turns it into a follow-up ticket.")
T1224_SCOUTS = [
    ("ES-NONCAPTCHA-ATS-ROLES", "employment", "econ-scout-noncaptcha-ats-senior-roles",
     "Find senior US-remote engineering roles on ATSs without captchas (Workable, Rippling ATS, BambooHR, JazzHR, "
     "Breezy, Teamtailor, Pinpoint, Dover, Recruitee, company career pages)",
     "Use public search (site:apply.workable.com, site:ats.rippling.com, site:*.bamboohr.com/careers, "
     "site:*.breezy.hr, site:*.teamtailor.com, site:jobs.dover.com, site:*.recruitee.com) for Senior/Staff/Principal "
     "software, mobile (iOS, React Native), AI/LLM or full-stack roles posted in the last " + _JOB_WINDOW + ", US remote. Write "
     "roles.tsv (url, company, role, ats, pay_range, remote_scope, degree_required, intro_video, first_published, "
     "has_captcha_on_form, evidence). Up to 25 rows; open each form page once (no submit) to record has_captcha_on_form."),
    ("ES-VC-PORTFOLIO-BOARDS", "employment", "econ-scout-vc-portfolio-job-boards-roles",
     "Sweep VC portfolio job boards (Getro/Consider boards) for senior US-remote roles off Ashby/Lever",
     "Public portfolio boards such as jobs.a16z.com, jobs.sequoiacap.com, jobs.greylock.com, jobs.accel.com, "
     "talent.ycombinator-adjacent boards, jobs.generalcatalyst.com, careers.foundersfund.com. Filter: engineering, "
     "Senior+, remote US, posted within the last " + _JOB_WINDOW + ", ATS not Ashby/Lever (Greenhouse, Workable, own page are fine). Write roles.tsv "
     "with the same columns as a job sweep (url, company, role, ats, pay_range, remote_scope, first_published, evidence)."),
    ("ES-HN-NOV-EMAIL-APPLY", "employment", "econ-scout-hn-november-email-apply-roles",
     "HN Who is hiring (November 2026): roles that accept email applications, drafted for Rodney",
     "Read the November 2026 HN Who is hiring thread via the Algolia API. Keep posts that say REMOTE (US or worldwide), "
     "senior engineering (mobile, AI, full-stack), pay >= $150K if shown (contract roles about $75/hr or more), and an email address to apply. Write roles.tsv "
     "(company, hn_url, role, pay, apply_email, ask). For the top 8, write a 4 to 6 sentence application email draft in "
     "drafts.tsv (subject format 'Role - Example Owner'). Drafts only; these are recruiter or hiring emails, so "
     "do not stage them in send_queue."),
    ("ES-VIBECODE-RESCUE", "consulting", "econ-scout-vibecode-app-rescue-buyer-leads",
     "Find founders publicly asking for help finishing or fixing apps built with Lovable, Bolt, Cursor, Replit or v0",
     "Search public posts from the last 14 days (Reddit JSON search in r/lovable, r/boltnewbuilders, r/cursor, r/replit, "
     "r/SaaS, r/startups, r/nocode; Indie Hackers; HN Algolia) for first-person asks like 'need a developer to finish', "
     "'app is broken', 'can't deploy', 'hire someone to fix my lovable app'. Drop scams, students, unpaid and equity-only. "
     "Write leads.tsv (url, author, platform, date, problem, budget_signal, fit_score 1-5, reply_angle). For fit_score >= 4, "
     "draft a 2 to 4 sentence helpful public-reply or DM text in drafts.tsv (no links except Rodney's site). Never post."),
    ("ES-FRACTIONAL-NETWORKS", "consulting", "econ-scout-fractional-network-consult-applications",
     "Map vetted freelance networks Rodney can join (A.Team, Braintrust, Gun.io, Arc.dev, Lemon.io, Contra, Toptal, Pangea)",
     "For each network: open application URL, whether a degree or intro video is required, typical senior rates for "
     "AI/mobile engineers, vetting steps, time to first project, and any captcha or test. Write networks.tsv "
     "(network, apply_url, degree_required, intro_video, rate_range, vetting, est_days_to_first_gig, captcha, notes) and "
     "rank the top 3 by expected dollars per hour of Rodney's time. Prepare profile text (headline, 120-word bio, 5 "
     "skills) as a draft in drafts.md. Do not create accounts; list account creation as a needs-rodney row."),
    ("ES-STALE-APPS-REBUILD", "consulting", "econ-scout-stale-app-rebuild-buyer-leads",
     "Find small businesses with outdated, poorly reviewed iOS apps who are likely buyers for a rebuild",
     "Use the iTunes Search API for business categories (fitness studios, clinics, restaurants, churches, property "
     "management, local services). Keep apps with >= 50 ratings, last update > 18 months ago, average rating <= 3.5 or "
     "recent reviews mentioning crashes or login problems, and a company website. Write leads.tsv (app, app_url, "
     "company, website, last_update, rating, top_complaint, public_business_contact, contact_source_url, fit_score). "
     "For fit_score >= 4 with a public business email, draft a 3 to 5 sentence first-touch in drafts.tsv and stage it "
     "only through tools/send_queue.py (it enforces suppression, caps, holiday and exclusions)."),
    ("ES-AI-PARTNER-DIRECTORIES", "partnerships", "econ-scout-ai-implementation-partnership-leads",
     "Partner directories that route paying clients to implementers (Expo, Supabase, Vercel, Stripe, OpenAI, Anthropic, Shopify)",
     "For each program: who qualifies, application URL, requirements (case studies, certifications, revenue), whether "
     "leads are routed to listed partners, cost (skip anything paid), and an estimate of lead volume. Also list 10 "
     "listed partner agencies that do AI or mobile work and might subcontract. Write partners.tsv and agencies.tsv. "
     "Draft application answers for the top 2 free programs in drafts.md; list submissions as needs-rodney rows."),
    ("ES-BTO-SPONSOR-LOOKALIKE", "sponsorship", "econ-scout-bto-podcast-sponsor-lookalike-leads",
     "Beat The Odds sponsorships: brands sponsoring comparable resilience, entrepreneurship and recovery podcasts",
     "Read the last 10 episode show notes or transcripts pages of 10 comparable mid-size podcasts (entrepreneurship, "
     "comeback stories, mental resilience, Black founders). Record each sponsor brand, the show it sponsored, offer code "
     "style, and a public partnerships or sponsorship contact. Also check podcast sponsorship marketplaces with free "
     "creator signup (Podcorn, Gumball, Heard, Podscribe marketplace) for fit. Write sponsors.tsv (brand, seen_on, "
     "episode_url, contact_url_or_email, category, fit_score) and draft 3 sponsor pitch emails for fit_score >= 4 in "
     "drafts.tsv, staged only through tools/send_queue.py."),
    ("ES-BTO-PATREON-CROSSPROMO", "distribution", "econ-scout-bto-patreon-crosspromo-partnership-leads",
     "Patreon growth for Beat The Odds: cross-promotion partners and newsletter swaps",
     "Find 15 creators with 1K to 50K audiences in adjacent niches (comeback stories, self-improvement, faith and "
     "resilience, founder journeys) who run a Patreon or newsletter and accept swaps or guest spots (check their "
     "pages for 'collab', 'guest', 'swap'). Write partners.tsv (creator, platform_url, audience_estimate, contact, "
     "swap_offer, fit_score) and draft 5 short swap pitches in drafts.tsv staged only through tools/send_queue.py. "
     "Do not promote SafeDose or Phantom."),
    ("ES-CWS-REVIEW-GAPS", "buyer-demand", "econ-scout-chrome-store-review-gap-buyer-demand",
     "Buyer demand from Chrome Web Store review complaints in screen capture, recording and feedback tools",
     "Read public Chrome Web Store listings for the 12 most-installed screen recording, screenshot annotation and "
     "bug-report extensions. Collect recent 1 to 2 star complaints (paywalls, broken exports, privacy, missing AI "
     "summaries). Write gaps.tsv (extension, listing_url, users, complaint, date, frequency) and a ranked list of the "
     "3 gaps ScreenHawk could close, with the evidence. Research only; do not post or promote anything."),
    ("ES-VOUCH-BUYER-ASKS", "buyer-demand", "econ-scout-vouch-buyer-intent-leads",
     "People publicly asking for the problem Vouch solves, for Vouch distribution replies",
     "Search Reddit JSON, HN Algolia and public forums (last 21 days) for first-person posts asking how to collect or "
     "verify testimonials or reviews, or how to show social proof on a site. Write leads.tsv (url, platform, date, ask, "
     "fit_score, reply_angle) and draft helpful replies for fit_score >= 4 in drafts.tsv. Never post; replies need "
     "Rodney or an approved distribution ticket."),
    ("ES-FUNDED-MOBILE-NEED", "consulting", "econ-scout-funded-no-mobile-app-consult-leads",
     "Recently funded companies with a web product but no mobile app (buyers for an iOS or React Native build)",
     "From funnels/funded-companies.tsv (last 14 days) plus public funding news, check each company's site and the App "
     "Store: web app exists, no iOS app or a thin one, product would benefit from mobile. Write leads.tsv (company, url, "
     "raise, app_store_status, need, public_business_contact, contact_source_url, fit_score, angle). For fit_score >= 4 "
     "with a public business email, draft a first-touch in drafts.tsv and stage only through tools/send_queue.py."),
]
for _sid, _fam, _slug, _title, _work in T1224_SCOUTS:
    STRATEGIES.append({"id": _sid, "family": _fam, "kind": "scout", "slug": _slug, "title": _title,
                       "work": _work + SCOUT_RULES, "estimate": 30})

BY_ID = {s["id"]: s for s in STRATEGIES}

FUND_FEEDS = [
    "https://news.google.com/rss/search?q=%22raises%22+%22seed%22+startup+when:3d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=%22series+a%22+raises+AI+when:3d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=%22pre-seed%22+raises+when:3d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=%22series+b%22+raises+software+when:3d&hl=en-US&gl=US&ceid=US:en",
    "https://techcrunch.com/category/venture/feed/",
    "https://hnrss.org/newest?q=raises",
]
RAISE_RE = re.compile(r"^(?P<co>[A-Z][\w.&' -]{1,40}?)\s+(?:reportedly\s+)?(?:raises|lands|secures|closes|nabs|bags|gets)\s+"
                      r"(?P<amt>[$€£][\d.,]+\s*(?:[MBK]|million|billion)?)?", re.I)
BSKY_QUERIES = ['"vibe coded"', '"lovable" help', '"bolt.new"', '"app store rejected"', '"shopify theme"',
                '"need someone to build" app', '"looking for a freelance developer"', '"fractional cto"',
                '"need help building" app', '"looking for an ai engineer"']
SCAM_RE = re.compile(r"(?i)(comment your email|drop your email|dm me your|send me your (cv|resume)|crypto|nft|token|"
                     r"airdrop|telegram|whatsapp|onlyfans|\$\d+\s*/\s*h(ou)?r\s*guaranteed|we are hiring!|apply now|"
                     r"job alert|#hiring|retweet|RT @)")
FIRST_PERSON = re.compile(r"(?i)\b(i|i'm|im|we|we're|my|our)\b")


def now_et(ts=None):
    return dt.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=ET)


def _fetch(url, ua="Mozilla/5.0", timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


class HttpBlocked(Exception):
    def __init__(self, url, status):
        self.url = url
        self.status = status
        super().__init__(f"HTTP {status} for {url}")


class RateLimited(HttpBlocked):
    def __init__(self, url, status=429):
        super().__init__(url, status)


def _record_http_status(kind, url, status):
    try:
        import source_coverage as sc
        sc.record_rate_limit(Path(__file__).resolve().parents[1], kind, url, status)
    except Exception:
        pass


def _fetch_json(url, timeout=10):
    """Fetch JSON. 429 and 403/401/404 are recorded and raised so callers skip the board (PM-035, PM-050)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404, 410, 429):
            _record_http_status("ats", url, e.code)
            if e.code == 429:
                raise RateLimited(url, 429) from e
            raise HttpBlocked(url, e.code) from e
        raise


def _state_path(q):
    return Path(q) / "state" / "econ-supply-state.json"


def load_state(q):
    try:
        return json.loads(_state_path(q).read_text())
    except (OSError, ValueError):
        return {"last_check": 0, "strategies": {}, "baseline": {}}


def save_state(q, st):
    p = _state_path(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1, sort_keys=True))
    tmp.replace(p)


def load_plan(q):
    plan = dict(PLAN_DEFAULT)
    try:
        plan.update(json.loads((Path(q) / "state" / "econ-plan.json").read_text()))
    except (OSError, ValueError):
        pass
    return plan


# ---------------------------------------------------------------- measurement
def executable_econ(q, now=None, pace=None):
    """Economic tickets a runner can start now, by lane. Codex lanes must also pass the budget/pace gate."""
    import lane_supply
    import value_tier
    q = Path(q)
    now_dt = now_et(now)
    claimed = q / "dispatch" / "claimed"
    try:
        import codex_quota
        if pace is None:
            pace = codex_quota.budget_allows(q, 1, economic=True)
        gate = lambda folder: codex_quota.budget_allows(q, value_tier.base_rank(folder),
                                                         economic=True, pace=pace, entry=folder)[0]
    except Exception:  # noqa: BLE001
        gate = lambda folder: True
    out = {"lanes": {}, "total": 0, "total_min": 0, "gated": 0, "pace": list(pace) if pace else None}
    for folder in sorted((q / "ready").iterdir()) if (q / "ready").is_dir() else []:
        try:
            if not lane_supply._eligible(folder, claimed, now_dt) or not value_tier.is_economic(folder):
                continue
        except Exception:  # noqa: BLE001
            continue
        if already_started(folder):
            continue
        runner = (lane_supply._first(folder / "LANE") or "headless").lower()
        if runner in CODEX_LANES and not gate(folder):
            out["gated"] += 1
            continue
        lane = lane_supply.lane_of(folder)
        d = out["lanes"].setdefault(lane, {"n": 0, "min": 0})
        d["n"] += 1
        d["min"] += lane_supply._est(folder)
    # Non-Codex runners: Instinct (Greenhouse/Lever) and Dots (Ashby) pending rows, ~12 min each.
    for name, path in (("instinct", q / "handoffs" / "instinct-apply-backlog.tsv"),
                       ("dots", q / "handoffs" / "ashby-captcha.tsv")):
        n = _pending_rows(path)
        if n:
            out["lanes"][name] = {"n": n, "min": n * 12}
    # Floor counts Mini runners only. Dots and Instinct backlogs are other agents' queues (reported, not counted),
    # so a large handoff file can never hide an empty Mini queue.
    mini = {k: v for k, v in out["lanes"].items() if k not in ("instinct", "dots")}
    out["total"] = sum(v["n"] for v in mini.values())
    out["total_min"] = sum(v["min"] for v in mini.values())
    return out


RUN_MARKERS = ("nohup-screen.out", "screen-run.log", "run.log", "codex.log", "nohup.out")


def already_started(folder):
    """A folder a runner already launched (screen sweeps started outside the dispatcher) is not waiting supply."""
    return any((Path(folder) / m).exists() for m in RUN_MARKERS)


# Statuses that mean the row is not a runnable apply. "sent T-123" and "skip: ..." must match too.
_PENDING_DONE = re.compile(
    r"(?i)^(applied|submitted|done|skip|skipped|dup|duplicate|failed|blocked|closed|"
    r"sent|informational|cancelled|canceled)\b"
)


def _norm_key(company, role):
    def n(x):
        return re.sub(r"[^a-z0-9]+", " ", (x or "").lower()).strip()
    return n(company), n(role)


def _applied_urls(queue):
    """Return (urls, company-role keys) already sent or on the Jobs Sheet."""

    """URLs already sent or recorded as applied, so they are not pending supply."""
    q = Path(queue)
    urls = set()
    keys = set()
    def _norm_url(u):
        u = (u or "").strip().rstrip("/")
        if u.endswith("/application") or u.endswith("/apply"):
            u = u.rsplit("/", 1)[0]
        return u

    def _add(u):
        u = _norm_url(u)
        if u.startswith("http"):
            urls.add(u)

    # handoffs/sent.tsv is headerless: time, task, agent, company, role, url, status
    sent = q / "handoffs" / "sent.tsv"
    try:
        with sent.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 5 and parts[0] != "sent_at":
                    keys.add(_norm_key(parts[3], parts[4]))
                for cell in parts:
                    if cell.startswith("http://") or cell.startswith("https://"):
                        _add(cell)
    except OSError:
        pass
    ledger = q / "sent-ledger.tsv"
    try:
        for r in csv.DictReader(ledger.open(encoding="utf-8", errors="replace"), delimiter="\t"):
            u = (r.get("url") or r.get("link") or "").strip()
            if u.startswith("http"):
                urls.add(u)
    except OSError:
        pass
    jobs = q / "state" / "jobs-values-latest.json"
    try:
        data = json.loads(jobs.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else (data.get("values") or data.get("rows") or [])
        for r in rows:
            if isinstance(r, dict):
                u = (r.get("url") or r.get("URL") or r.get("link") or "").strip()
                if u.startswith("http"):
                    urls.add(u)
            elif isinstance(r, (list, tuple)):
                for cell in r:
                    if isinstance(cell, str) and cell.startswith("http"):
                        urls.add(cell.strip())
    except (OSError, ValueError):
        pass
    prep = q / "handoffs" / "apply-prep"
    if prep.is_dir():
        for pth in prep.glob("*.tsv"):
            try:
                for r in csv.DictReader(pth.open(encoding="utf-8", errors="replace"), delimiter="\t"):
                    verdict = (r.get("verdict") or r.get("status") or "").strip().lower()
                    if verdict in {"applied", "submitted", "sent", "skip", "skipped", "dup", "duplicate", "closed", "cancelled", "canceled"}:
                        u = (r.get("url") or "").strip()
                        if u.startswith("http"):
                            urls.add(u)
            except OSError:
                pass
    # Same Jobs Sheet exports build_batch.jobs_seen() uses
    import glob, os
    files = sorted(set(
        glob.glob(str(q / "verify" / "jobs-all*.csv")) + glob.glob(str(Path.home() / "jobs-*" / "jobs-all*.csv"))
    ))
    import csv as _csv
    for fp in files:
        try:
            with open(fp, encoding="utf-8-sig", newline="") as fh:
                for r in _csv.DictReader(fh):
                    _add(r.get("URL") or r.get("url") or "")
                    keys.add(_norm_key(r.get("Company") or r.get("company") or "", r.get("Role") or r.get("role") or ""))
        except OSError:
            pass
    return urls, keys


def _pending_rows(path, queue=None):
    path = Path(path)
    try:
        rows = list(csv.DictReader(path.open(encoding="utf-8", errors="replace"), delimiter="\t"))
    except OSError:
        return 0
    q = Path(queue) if queue is not None else (path.parent.parent if path.parent.name == "handoffs" else path.parent)
    already, keys = _applied_urls(q)
    n = 0
    for r in rows:
        status = (r.get("status") or "").strip()
        if status and _PENDING_DONE.match(status):
            continue
        url = (r.get("url") or "").strip().rstrip("/")
        if url.endswith("/application") or url.endswith("/apply"):
            url = url.rsplit("/", 1)[0]
        if url and url in already:
            continue
        if _norm_key(r.get("company") or "", r.get("role") or "") in keys:
            continue
        n += 1
    return n


def _count_lines(path):
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def progress_counters(q, home=None):
    """Monotonic counters; progress = difference between two checks."""
    q = Path(q)
    home = Path(home or Path.home())
    verified_econ = 0
    claimed = q / "dispatch" / "claimed"
    try:
        import value_tier
        cutoff = time.time() - 36 * 3600
        for d in claimed.iterdir() if claimed.is_dir() else []:
            v = d / "verified.md"
            try:
                if v.stat().st_mtime < cutoff:
                    continue
            except OSError:
                continue
            txt = v.read_text(errors="ignore")[:2000]
            if "PASS" not in txt.upper() and "VERIFIED" not in txt.upper():
                continue
            name = next((p.name for p in list((q / "completed").glob(d.name + "-*"))[:1]), "") or \
                next((p.name for p in list(home.glob(d.name + "-*"))[:1]), d.name)
            if value_tier.is_economic(name):
                verified_econ += 1
    except Exception:  # noqa: BLE001
        pass
    return {
        "verified_econ_tickets": verified_econ,
        "sent_ledger_rows": _count_lines(q / "sent-ledger.tsv"),
        "instinct_rows": _count_lines(q / "handoffs" / "instinct-apply-backlog.tsv"),
        "dots_rows": _count_lines(q / "handoffs" / "ashby-captcha.tsv"),
        "buyer_leads": _count_lines(q / "funnels" / "buyer-intent-leads.tsv"),
        "funded_companies": _count_lines(q / "funnels" / "funded-companies.tsv"),
        "opportunity_ledger": _count_lines(q / "funnels" / "opportunity-ledger.tsv"),
    }


def progress_delta(before, after):
    return {k: max(0, after.get(k, 0) - before.get(k, 0)) for k in after} if before else {k: 0 for k in after}


# ---------------------------------------------------------------- feeds (zero model)
DESC_PREFIX_RE = re.compile(
    r"(?ix)^(?:an?\s+)?(?:(?:ai|artificial\s+intelligence|autonomous(?:\s+driving)?|"
    r"security|cyber(?:\s*security)?|fintech|climate|health(?:care)?|robotics|"
    r"devtools?|saas|crypto)\s+)*(?:startup|company|firm|scale-?up)\s+"
)
BAD_COMPANY_RE = re.compile(r"(?i)\b(valuation|falling|why |how |reportedly)\b")
OTHER_ATS_LOGIC_VERSION = 2
ZERO_PAUSE_AFTER = 5
ZERO_PAUSE_H = 24.0


def clean_company_name(name: str) -> str:
    """Strip headline descriptor / 'startup' prefixes so slugify hits the real company."""
    s = re.sub(r"\s+", " ", (name or "")).strip(" -'")
    s = DESC_PREFIX_RE.sub("", s).strip(" -'")
    return s or (name or "").strip()


def is_plausible_company(name: str) -> bool:
    s = clean_company_name(name)
    if not s or len(s.split()) > 4 or BAD_COMPANY_RE.search(s):
        return False
    return True


def _company_slugs(name):
    name = clean_company_name(name)
    base = re.sub(r"(?i)\b(inc|labs?|ai|technologies|technology|health|hq|co)\b\.?", "", name).strip()
    cand = []
    for s in (name, base):
        s = s.lower()
        for v in (re.sub(r"[^a-z0-9]", "", s), re.sub(r"[^a-z0-9]+", "-", s).strip("-")):
            if v and v not in cand and len(v) >= 3:
                cand.append(v)
    return cand[:4]


def parse_funding_titles(xml_text):
    out = []
    for m in re.finditer(r"<item>.*?<title>(.*?)</title>.*?<link>(.*?)</link>", xml_text, re.S):
        title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip()
        link = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(2))).strip()
        title = re.sub(r"\s+-\s+[^-]{2,40}$", "", title)  # strip " - Publisher"
        r = RAISE_RE.match(title)
        if not r:
            continue
        co = clean_company_name(r.group("co").strip(" -'"))
        if not is_plausible_company(co) or co.lower() in ("startup", "company", "this startup"):
            continue
        out.append({"company": co, "amount": (r.group("amt") or "").strip(), "headline": title, "url": link})
    return out


def _probe_boards(slug):
    """Return list of (company_slug, title, location, url, source) from any public board that answers."""
    import ats_board_sweep as abs_
    rows = []
    for fn in (abs_.gh, abs_.ash, abs_.lv):
        try:
            r = fn(slug)
        except Exception:  # noqa: BLE001
            r = []
        if r:
            rows += r
            return rows, fn.__name__
    for kind, url in (("workable", f"https://apply.workable.com/api/v1/widget/accounts/{slug}"),
                      ("smartrecruiters", f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"),
                      ("recruitee", f"https://{slug}.recruitee.com/api/offers/")):
        try:
            d = _fetch_json(url, timeout=10)
        except (RateLimited, HttpBlocked):
            continue
        except Exception:  # noqa: BLE001
            continue
        if kind == "workable":
            for j in d.get("jobs") or []:
                loc = " ".join(str(j.get(k) or "") for k in ("city", "state", "country")) + (" Remote" if j.get("telecommuting") else " Hybrid-or-onsite")
                rows.append((slug, j.get("title", ""), loc, j.get("url") or j.get("shortlink") or "", "workable"))
        elif kind == "smartrecruiters":
            for j in d.get("content") or []:
                l = j.get("location") or {}
                loc = f"{l.get('city','')} {l.get('country','')}" + (" Remote" if l.get("remote") else " Hybrid-or-onsite")
                rows.append((slug, j.get("name", ""), loc, f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", "smartrecruiters"))
        elif kind == "recruitee":
            for j in d.get("offers") or []:
                loc = (j.get("location") or "") + (" Remote" if j.get("remote") else " Hybrid-or-onsite")
                rows.append((slug, j.get("title", ""), loc, j.get("careers_url", ""), "recruitee"))
        if rows:
            return rows, kind
    return rows, ""


def _role_filter(rows, reasons=None):
    import ats_board_sweep as abs_
    out = []
    for c, t, l, u, s in rows:
        why = []
        if not u:
            why.append("no-url")
        if not abs_.OK.search(t):
            why.append("title-not-ok")
        if abs_.BAD.search(t):
            why.append("title-bad")
        if not abs_.LVL.search(t):
            why.append("seniority")
        if not re.search(r"(?i)remote", l or ""):
            why.append("not-remote")
        if re.search(r"(?i)hybrid|onsite|on-site|in office", l or ""):
            why.append("hybrid-or-onsite")
        if abs_.NONUS.search(l or ""):
            why.append("non-us")
        if why:
            if reasons is not None:
                reasons.append({"company": c, "title": t, "location": l, "url": u, "source": s,
                                "stage": "role-filter", "reasons": why})
            continue
        out.append({"company": c.replace("-", " ").title(), "title": t, "location": l.strip(), "url": u,
                    "source": s + " public board API"})
    return out


def _write_rejections(q, filename, rows):
    if not rows:
        return
    path = Path(q) / "funnels" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", encoding="utf-8") as fh:
        if new:
            fh.write("found_et\tcompany\ttitle\tlocation\turl\tsource\tstage\treasons\n")
        when = now_et().strftime("%Y-%m-%d %H:%M")
        for r in rows:
            fh.write("\t".join([
                when,
                str(r.get("company") or "").replace("\t", " "),
                str(r.get("title") or "").replace("\t", " "),
                str(r.get("location") or "").replace("\t", " "),
                str(r.get("url") or "").replace("\t", " "),
                str(r.get("source") or "").replace("\t", " "),
                str(r.get("stage") or ""),
                ",".join(r.get("reasons") or []),
            ]) + "\n")


def _route_roles(q, roles, label, dry_run=False):
    """Same path as ats_board_sweep: apply_stager filters ($150K, US remote, degree, exclusions, active interviews)."""
    if not roles:
        return {"clean": 0}
    import apply_stager as a
    import ats_board_sweep as abs_
    home = Path.home()
    good = a.eligible([dict(r, source_task="T-x") for r in roles], q, home, dt.date.today())
    res = {"clean": len(good)}
    kept = {r.get("url") for r in good}
    res["rejected"] = [dict(r, stage="apply_stager",
                            reasons=["apply_stager.eligible (job criteria, exclusion, or company cap)"])
                       for r in roles if r.get("url") not in kept]
    if dry_run or not good:
        return res
    res["instinct"] = abs_.to_instinct_backlog(good)
    res["dots"] = abs_.to_dots_captcha(good)
    rest = [r for r in good if r["source"].split()[0] not in ("greenhouse", "lever", "ashby")]
    if rest:
        from task_ids import allocate_task_ids
        n = allocate_task_ids(1)[0]
        stamp = dt.datetime.now().strftime("%m%d-%H%M")
        d = home / f"T-{n}-source-roles-{label}-{stamp}"
        (d / "evidence").mkdir(parents=True)
        with open(d / "evidence" / "roles.tsv", "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            w.writerow(["company", "title", "location", "url", "source"])
            for r in rest:
                w.writerow([r["company"], r["title"], r["location"], r["url"], r["source"]])
        (d / "RESULT.md").write_text(f"STATUS: SUCCESS\n\n{label} {stamp}: {len(rest)} apply_guard-clean roles from "
                                     f"less-used ATS boards. Script-only, no apply.\n")
        st = a.maybe_stage(q, log=lambda *x: None, force=True)
        res["folder"] = d.name
        res["staged"] = st.get("staged", [])
    return res


def feed_funded_ats(q, dry_run=False, budget_sec=150):
    q = Path(q)
    t0 = time.time()
    seen_path = q / "funnels" / "funded-companies.tsv"
    have = set()
    if seen_path.exists():
        have = {r.split("\t")[1].lower() for r in seen_path.read_text(errors="ignore").splitlines()[1:] if "\t" in r}
    found = []
    for u in FUND_FEEDS:
        try:
            found += parse_funding_titles(_fetch(u, ua=UA_FEED))
        except Exception:  # noqa: BLE001
            continue
    uniq = {}
    for f in found:
        k = f["company"].lower()
        if k not in have and k not in uniq:
            uniq[k] = f
    boards, roles, rejected = 0, [], []
    rows_out = []
    # t1392u: reserve each funded company in the central ledger at pick time; skip ones a sibling holds
    # or already researched in the last 7 days, and share what this pass learned.
    _sc, _agent = None, "econ_supply:funded-ats"
    if not dry_run and uniq:
        try:
            import source_coverage as _sc
            _res = _sc.reserve_many(q, "company", [f["company"] for f in uniq.values()], _agent)
            _skip = set(_res.get("skipped") or {})
            uniq = {k: f for k, f in uniq.items() if f["company"] not in _skip}
        except Exception:  # noqa: BLE001
            _sc = None
    for k, f in uniq.items():
        board = ""
        n_before = len(roles)
        if time.time() - t0 < budget_sec:
            for slug in _company_slugs(f["company"]):
                r, kind = _probe_boards(slug)
                if kind:
                    board = f"{kind}:{slug}"
                    boards += 1
                    roles += _role_filter(r, reasons=rejected)
                    break
        rows_out.append([now_et().strftime("%Y-%m-%d %H:%M"), f["company"], f["amount"], board, f["url"], f["headline"][:200]])
        if _sc is not None:
            try:
                _sc.record_findings(q, "company", f["company"], _agent,
                                    f"funding {f['amount'] or 'n/a'}; board {board or 'none found'}; "
                                    f"{len(roles) - n_before} roles passed the filter",
                                    sources=[f["url"]], outcome="board" if board else "no-board",
                                    data={"source": "funding-news", "board": board})
            except Exception:  # noqa: BLE001
                pass
    if not dry_run and rows_out:
        new = not seen_path.exists()
        seen_path.parent.mkdir(parents=True, exist_ok=True)
        with seen_path.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("found_et\tcompany\tamount\tboard\turl\theadline\n")
            for r in rows_out:
                fh.write("\t".join(str(x).replace("\t", " ") for x in r) + "\n")
        # Feed the existing nightly ATS sweep with boards it can read.
        ats = q / "ats-companies.txt"
        existing = set(ats.read_text(errors="ignore").split()) if ats.exists() else set()
        add = []
        for r in rows_out:
            if r[3].startswith(("gh:", "ash:", "lv:")):
                kind, slug = r[3].split(":", 1)
                key = {"gh": "gh", "ash": "ashby", "lv": "lever"}[kind]
                if slug not in existing:
                    add.append(f"{key} {slug}")
        if add:
            with ats.open("a") as fh:
                fh.write("\n".join(add) + "\n")
    routed = _route_roles(q, roles, "funded-ats", dry_run=dry_run)
    rejected += routed.get("rejected") or []
    if not dry_run:
        _write_rejections(q, "funded-ats-rejections.tsv", rejected)
    return {"headlines": len(found), "new_companies": len(rows_out), "boards": boards, "roles": len(roles),
            "routed": routed, "rejections": len(rejected), "yield": len(rows_out) + routed.get("clean", 0),
            "qualified": routed.get("clean", 0)}


WORKABLE_QUERIES = (
    "senior software engineer", "staff software engineer", "senior ios engineer",
    "senior full stack engineer", "senior ai engineer", "senior react native engineer",
    "senior frontend engineer", "senior backend engineer",
    "Staff Engineer", "Principal Engineer", "AI Engineer", "iOS",
)


def feed_workable_search(q, dry_run=False, st=None):
    st = st if st is not None else {}
    cur = dict(st.get("workable") or {"query_i": 0, "offset": 0})
    start = int(cur.get("query_i") or 0) % len(WORKABLE_QUERIES)
    offset = int(cur.get("offset") or 0)
    roles = []
    for i in range(4):
        query = WORKABLE_QUERIES[(start + i) % len(WORKABLE_QUERIES)]
        params = {"query": query, "location": "United States", "workplace": "remote"}
        if offset:
            params["offset"] = offset
            params["page"] = (offset // 20) + 1
        url = "https://jobs.workable.com/api/v1/jobs?" + urllib.parse.urlencode(params)
        try:
            d = json.loads(_fetch(url))
        except Exception:  # noqa: BLE001
            continue
        for j in d.get("jobs") or []:
            loc_obj = j.get("location") or {}
            loc = " ".join(str(loc_obj.get(k) or "") for k in ("city", "subregion", "countryName"))
            remote = (str(j.get("workplace") or "").lower() == "remote")
            co = (j.get("company") or {}).get("title") or ""
            u = j.get("url") or ""
            if not u:
                continue
            roles.append((co, j.get("title", ""), loc + (" Remote" if remote else " Hybrid-or-onsite"), u, "workable"))
    seen = set()
    uniq = [r for r in roles if not (r[3] in seen or seen.add(r[3]))]
    clean = _role_filter(uniq)
    routed = _route_roles(Path(q), clean, "workable-search", dry_run=dry_run)
    if routed.get("clean", 0) == 0:
        if len(uniq) == 0 or offset + max(len(uniq), 20) > 200:
            cur["query_i"] = (start + 4) % len(WORKABLE_QUERIES)
            cur["offset"] = 0
        else:
            cur["offset"] = offset + max(len(uniq), 20)
    else:
        cur["offset"] = 0
    if not dry_run:
        st["workable"] = cur
    return {"postings": len(uniq), "roles": len(clean), "routed": routed, "yield": routed.get("clean", 0),
            "qualified": routed.get("clean", 0), "query_i": cur["query_i"], "offset": cur["offset"]}


SELLER_RE = re.compile(r"(?i)(commissions? (are )?open|drop me a line|available for (hire|work)|open to work|hire me|"
                       r"my services|i build|i can build|dm me if you need|license|portfolio|for hire)")
ASK_RE = re.compile(r"(?i)\b(i|we)('m| am|'re| are)?\s+(currently\s+)?(looking for|need|seeking|want to hire|trying to find)\s+"
                    r"(a|an|some)?\s*(good\s+|freelance\s+|contract\s+|part.time\s+|technical\s+)?"
                    r"(developer|engineer|dev|programmer|app developer|ios developer|react native developer|ai engineer|"
                    r"fractional cto|cto|someone to (build|help build|make))")


def bsky_is_buyer(text):
    """First-person ask to hire or find a builder. Sellers, scams and recruiting blasts are dropped."""
    if SCAM_RE.search(text) or SELLER_RE.search(text):
        return False
    return bool(ASK_RE.search(text))


def feed_bsky_buyer(q, dry_run=False, days=10, st=None):
    q = Path(q)
    path = q / "funnels" / "buyer-intent-leads.tsv"
    have = set()
    if path.exists():
        have = {r.split("\t")[2] for r in path.read_text(errors="ignore").splitlines()[1:] if r.count("\t") >= 2}
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    st = st if st is not None else {}
    cursors = dict(st.get("bsky_cursors") or {})
    rows, scanned = [], 0
    for query in BSKY_QUERIES:
        params = {"q": query, "limit": 50, "sort": "latest", "lang": "en"}
        if cursors.get(query):
            params["cursor"] = cursors[query]
        url = "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?" + urllib.parse.urlencode(params)
        try:
            d = json.loads(_fetch(url))
        except Exception:  # noqa: BLE001
            continue
        if d.get("cursor"):
            cursors[query] = d["cursor"]
        for p in d.get("posts") or []:
            scanned += 1
            rec = p.get("record") or {}
            text = (rec.get("text") or "").replace("\n", " ").replace("\t", " ")
            try:
                when = dt.datetime.fromisoformat(rec.get("createdAt", "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if when < cutoff or not bsky_is_buyer(text):
                continue
            handle = (p.get("author") or {}).get("handle", "")
            post_url = f"https://bsky.app/profile/{handle}/post/{p.get('uri','').rsplit('/',1)[-1]}"
            if post_url in have:
                continue
            have.add(post_url)
            rows.append([now_et().strftime("%Y-%m-%d %H:%M"), "bluesky", post_url, handle, when.strftime("%Y-%m-%d"),
                         query.strip('"'), text[:400]])
    if rows and not dry_run:
        new = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("found_et\tsource\turl\tauthor\tposted\tquery\ttext\n")
            for r in rows:
                fh.write("\t".join(r) + "\n")
    if not dry_run:
        st["bsky_cursors"] = cursors
    return {"scanned": scanned, "new_leads": len(rows), "yield": len(rows), "qualified": len(rows)}


FRESH_SLICE = 450
FRESH_HOURS = 24


def _seen_urls(q):
    p = Path(q) / "funnels" / "fresh-postings-seen.tsv"
    try:
        return p, {l.split("\t")[1] for l in p.read_text(errors="ignore").splitlines() if "\t" in l}
    except OSError:
        return p, set()


def _known_boards(q, kind):
    import ats_board_sweep as abs_
    base = {"ashby": abs_.AS, "gh": abs_.GH}[kind]
    out = list(dict.fromkeys(base))
    return out


def _parse_iso(v):
    try:
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def _fresh_feed(q, kind, dry_run=False, st=None, fetch=None, now=None):
    """Rescan a rotating slice of known boards; keep postings first published in the last 24 h and never seen."""
    import concurrent.futures as cf
    q = Path(q)
    st = st if st is not None else {}
    boards = _known_boards(q, kind)
    cur = int(st.get(f"cursor_{kind}", 0)) % max(1, len(boards))
    part = (boards[cur:] + boards[:cur])[:FRESH_SLICE]
    if not dry_run:
        st[f"cursor_{kind}"] = (cur + len(part)) % max(1, len(boards))
    cutoff = (now or dt.datetime.now(dt.timezone.utc)) - dt.timedelta(hours=FRESH_HOURS)
    fetch = fetch or (lambda u: json.loads(_fetch(u, timeout=12)))

    def one(slug):
        rows = []
        try:
            if kind == "ashby":
                d = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{slug}") or {}
                for j in d.get("jobs") or []:
                    w = _parse_iso(j.get("publishedAt"))
                    loc = (j.get("location") or "") + (" Remote" if (j.get("workplaceType") or "").lower() == "remote" else " Hybrid-or-onsite")
                    rows.append((slug, j.get("title", ""), loc, j.get("jobUrl", ""), "ashby", w))
            else:
                d = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs") or {}
                for j in d.get("jobs") or []:
                    w = _parse_iso(j.get("first_published") or j.get("updated_at"))
                    rows.append((slug, j.get("title", ""), (j.get("location") or {}).get("name", ""), j.get("absolute_url", ""), "greenhouse", w))
        except Exception:  # noqa: BLE001
            pass
        return rows
    with cf.ThreadPoolExecutor(16) as ex:
        allrows = [r for rows in ex.map(one, part) for r in rows]
    seen_path, seen = _seen_urls(q)
    fresh = [r for r in allrows if r[5] and r[5] >= cutoff and r[3] and r[3] not in seen]
    roles = _role_filter([r[:5] for r in fresh])
    if not dry_run and fresh:
        seen_path.parent.mkdir(parents=True, exist_ok=True)
        with seen_path.open("a", encoding="utf-8") as fh:
            for r in fresh:
                fh.write(f"{now_et().strftime('%Y-%m-%d %H:%M')}\t{r[3]}\t{kind}\n")
    routed = _route_roles(q, roles, f"{kind}-fresh", dry_run=dry_run)
    return {"boards": len(part), "postings": len(allrows), "fresh_24h_new": len(fresh), "roles": len(roles),
            "routed": routed, "yield": routed.get("clean", 0), "qualified": routed.get("clean", 0)}


def feed_ashby_fresh(q, dry_run=False, st=None):
    return _fresh_feed(q, "ashby", dry_run=dry_run, st=st)


def feed_gh_fresh(q, dry_run=False, st=None):
    return _fresh_feed(q, "gh", dry_run=dry_run, st=st)


def feed_funded_other_ats(q, dry_run=False, st=None, budget_sec=150):
    q = Path(q)
    path = q / "funnels" / "funded-companies.tsv"
    try:
        rows = list(csv.DictReader(open(path, encoding="utf-8", errors="replace"), delimiter="\t"))
    except OSError:
        rows = []
    st = st if st is not None else {}
    if st.get("other_ats_logic_version") != OTHER_ATS_LOGIC_VERSION:
        st["other_ats_logic_version"] = OTHER_ATS_LOGIC_VERSION
        st["other_ats_probed"] = []
        st.setdefault("zero_runs", 0)
        # reset at the strategy record if we were handed the rec dict
        st["zero_runs"] = 0
    done = set(st.get("other_ats_probed", []))
    t0 = time.time()
    roles, probed, boards = [], 0, []
    for r in rows:
        co = clean_company_name((r.get("company") or "").strip())
        if not co or not is_plausible_company(co) or co.lower() in done or (r.get("board") or "").split(":")[0] in ("smartrecruiters", "recruitee", "lv"):
            continue
        if time.time() - t0 > budget_sec:
            break
        probed += 1
        done.add(co.lower())
        slugs = _company_slugs(co) + [re.sub(r"[^a-z0-9]", "", co.lower()) + "inc", re.sub(r"[^a-z0-9]", "", co.lower()) + "hq"]
        for slug in dict.fromkeys(slugs):
            found = []
            for kind, url in (("smartrecruiters", f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"),
                              ("recruitee", f"https://{slug}.recruitee.com/api/offers/"),
                              ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json"),
                              ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}"),
                              ("workable", f"https://apply.workable.com/api/v1/widget/accounts/{slug}"),
                              ("rippling", f"https://ats.rippling.com/{slug}")):
                try:
                    d = json.loads(_fetch(url, timeout=8))
                except Exception:  # noqa: BLE001
                    continue
                if kind == "smartrecruiters":
                    for j in d.get("content") or []:
                        l = j.get("location") or {}
                        found.append((slug, j.get("name", ""), f"{l.get('city','')} {l.get('country','')}" + (" Remote" if l.get("remote") else " Hybrid-or-onsite"),
                                      f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}", "smartrecruiters"))
                elif kind == "recruitee":
                    for j in d.get("offers") or []:
                        found.append((slug, j.get("title", ""), (j.get("location") or "") + (" Remote" if j.get("remote") else " Hybrid-or-onsite"),
                                      j.get("careers_url", ""), "recruitee"))
                elif kind == "ashby":
                    for j in (d.get("jobs") or []):
                        loc = (j.get("locationName") or j.get("location") or "")
                        remote = bool(j.get("isRemote") or (j.get("workplaceType") or "").lower() == "remote")
                        found.append((slug, j.get("title", ""), loc + (" Remote" if remote else " Hybrid-or-onsite"),
                                      j.get("jobUrl") or j.get("applyUrl") or "", "ashby"))
                elif kind == "workable":
                    for j in (d.get("jobs") or []):
                        loc = " ".join(str(j.get(k) or "") for k in ("city", "state", "country"))
                        found.append((slug, j.get("title", ""), loc + (" Remote" if j.get("telecommuting") else " Hybrid-or-onsite"),
                                      j.get("url") or j.get("shortlink") or "", "workable"))
                elif kind == "rippling" and isinstance(d, dict):
                    jobs = d.get("jobs") or d.get("data") or []
                    for j in jobs if isinstance(jobs, list) else []:
                        if not isinstance(j, dict):
                            continue
                        found.append((slug, j.get("title") or j.get("name") or "", (j.get("location") or "") + " Remote",
                                      j.get("url") or j.get("absolute_url") or "", "rippling"))
                elif isinstance(d, list):
                    for j in d:
                        found.append((slug, j.get("text", ""), (j.get("categories") or {}).get("location", "") + (" Remote" if (j.get("workplaceType") or "").lower() == "remote" else " Hybrid-or-onsite"),
                                      j.get("hostedUrl", ""), "lever"))
                if found:
                    boards.append(f"{kind}:{slug}")
                    break
            if found:
                roles += _role_filter(found)
                break
    if not dry_run:
        st["other_ats_probed"] = sorted(done)[-2000:]
    routed = _route_roles(q, roles, "funded-other-ats", dry_run=dry_run)
    return {"probed": probed, "boards": boards[:20], "roles": len(roles), "routed": routed,
            "yield": routed.get("clean", 0), "qualified": routed.get("clean", 0)}


FEEDS = {"ES-FUNDED-ATS": feed_funded_ats, "ES-WORKABLE-SEARCH": feed_workable_search, "ES-BSKY-BUYER": feed_bsky_buyer,
         "ES-ASHBY-FRESH": feed_ashby_fresh, "ES-GH-FRESH": feed_gh_fresh, "ES-FUNDED-OTHER-ATS": feed_funded_other_ats}
STATEFUL_FEEDS = {"ES-ASHBY-FRESH", "ES-GH-FRESH", "ES-FUNDED-OTHER-ATS", "ES-WORKABLE-SEARCH", "ES-BSKY-BUYER"}
YIELD_COOLDOWN_H = 2.0

QUALIFY_BUYER = {"id": "ES-BUYER-QUALIFY", "slug": "econ-buyer-intent-leads-qualify-and-draft-replies",
                 "title": "Qualify new buyer-intent posts and draft replies",
                 "work": "Read rows added in the last 24 h to ~/agent-queue/funnels/buyer-intent-leads.tsv. Open each post. "
                         "Keep only real first-person requests for paid software help that fit Rodney (AI/LLM, iOS, React "
                         "Native, full-stack MVPs) and are not recruiting spam, crypto or 'comment your email' bait. Write "
                         "qualified.tsv (url, author, need, budget_signal, fit_score 1-5, reply_path). For fit_score >= 4 "
                         "draft a 2 to 4 sentence reply in drafts.tsv (plain, specific, no em or en dashes). Do not post "
                         "replies publicly: public replies need Rodney's approval, so add one needs-rodney.tsv row listing "
                         "the drafts. Email drafts to a public business address go only through tools/send_queue.py."}


def stage_scout(q, strat, dry_run=False, log=None):
    import overnight_topup as ot
    try:  # Nov 26 2026 review: no new discovery round while the pathway backlog exceeds 2 business days of execution
        import supply_gate as _sg
        _closed, _why = _sg.closed_for(q, strat.get("slug", ""))
        if _closed:
            _sg.log_skip(q, "econ-supply", strat.get("slug", ""), _why)
            return []
    except Exception:  # noqa: BLE001
        pass
    spec = ot._spec(
        slug=strat["slug"], title=strat["title"], purpose="Rodney t1167u: continuous economic work generation; "
        f"strategy {strat['id']} (econ_supply rotation)", outcome="qualified opportunities with evidence URLs and "
        "executable follow-ups (drafts, needs-rodney rows), counts in RESULT.md", verify="RESULT.md with STATUS and a "
        "TSV of leads with evidence URLs", estimate=int(strat.get("estimate", 40)), keys=[strat["slug"]], source=f"econ_supply.py {strat['id']}",
        extra=strat["work"] + f"\n\nStrategy: {strat['id']}\nPrivacy: never include Rodney's home address, phone or "
        "personal details; footers use only the business street address; never mention any business entity.",
        category="analysis", lane="headless", model="gpt-6.2-sol", area="Revenue", value="B", kind="system")
    # t1725u: money scouting stages nothing unless it feeds a binding constraint.
    try:
        import specialist_objectives as _so
        if not _so.generator_may_stage(q, spec):
            if log:
                try:
                    log("watchdog", "constraint-throttle", f"econ-supply {strat.get('id')}: no binding constraint")
                except Exception:
                    pass
            return []
    except Exception:
        pass
    staged = ot.stage_specs(Path(q), [spec], int(strat.get("estimate", 40)), log or (lambda *a: None), dry_run)
    if staged and not dry_run:
        try:
            ot.promote_staged(Path(q), log or (lambda *a: None), False, staged)
        except Exception:  # noqa: BLE001
            pass
    return [s["id"] for s in staged]


# ---------------------------------------------------------------- apply prep (Nov 24 2026)
# Root cause of the Nov 24 idle repeats: 0 economic tickets were runnable on Mini lanes while 549 apply rows sat in
# the Instinct and Dots backlogs, and every discovery strategy was cooling down. The part of an application that
# needs no signed-in browser (is the posting still live, original publish date, does it meet the job criteria,
# draft free-text answers from known facts) is headless work. Stage it in batches so the Mini always has runnable
# economic tickets and Instinct and Dots only get live, fitting roles. Nothing is submitted, sent or opened signed in.
PREP_BACKLOGS = (("instinct", "handoffs/instinct-apply-backlog.tsv"), ("dots", "handoffs/ashby-captcha.tsv"))
PREP_STATE = "state/apply-prep.json"
PREP_OUT = "handoffs/apply-prep"
PREP_BATCH = 10
PREP_PER_CHECK = 2
PREP_MAX_WAITING = 4
PREP_FIELDS = ("url", "company", "role", "verdict", "reason", "first_published", "pay_range", "evidence")
_DONE_STATUS = re.compile(r"(?i)^(applied|submitted|done|skip|skipped|dup|duplicate|failed|blocked|closed)")


def _prep_state(q):
    try:
        return json.loads((Path(q) / PREP_STATE).read_text())
    except (OSError, ValueError):
        return {"urls": {}}


def _save_prep_state(q, st):
    p = Path(q) / PREP_STATE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(p)


def _excluded_name(text):
    try:
        import apply_stager
        names = apply_stager.EXCLUDED
    except Exception:  # noqa: BLE001
        names = ("company-11", "company-01", "company-02", "company-03", "company-07", "company-04", "company-05", "company-06",
                 "company-08", "formerco", "partnerco")
    low = (text or "").lower()
    return any(n in low for n in names)


def prep_candidates(q):
    st = _prep_state(q)
    out = []
    for lane, rel in PREP_BACKLOGS:
        try:
            rows = list(csv.DictReader(open(Path(q) / rel, encoding="utf-8", errors="replace"), delimiter="\t"))
        except OSError:
            continue
        for r in rows:
            url = (r.get("url") or "").strip()
            if not url.startswith("http") or _DONE_STATUS.match((r.get("status") or "").strip()):
                continue
            if url in st.get("urls", {}) or _excluded_name(f"{r.get('company')} {r.get('role')}"):
                continue
            out.append((lane, {"url": url, "company": (r.get("company") or "").strip(), "role": (r.get("role") or "").strip()}))
    return out


def prep_waiting(q):
    ready = Path(q) / "ready"
    return sum(1 for f in ready.iterdir() if "apply-prep" in f.name and not already_started(f)) if ready.is_dir() else 0


def stage_apply_prep(q, n=PREP_PER_CHECK, dry_run=False, log=None):
    """Stage up to n headless apply-prep tickets of PREP_BATCH backlog rows each. Returns staged ticket ids."""
    q = Path(q)
    room = max(0, PREP_MAX_WAITING - prep_waiting(q))
    cands = prep_candidates(q)
    if not room or not cands:
        return []
    import overnight_topup as ot
    st = _prep_state(q)
    out_dir = q / PREP_OUT
    stamp = now_et().strftime("%Y%m%d-%H%M")
    ids = []
    for b in range(min(n, room)):
        batch = cands[b * PREP_BATCH:(b + 1) * PREP_BATCH]
        if not batch:
            break
        lane = batch[0][0]
        slug = f"econ-apply-prep-{lane}-{stamp}-{b + 1}"
        rows = "\n".join(f"{r['url']}\t{r['company']}\t{r['role']}" for _, r in batch)
        work = (
            "For each role below (url, company, role), using only public pages and public ATS APIs (Greenhouse "
            "boards-api, Lever postings API, Ashby posting-api), signed out, no browser login:\n"
            "1. Is the posting still live? 2. Original publish date (first_published / createdAt / publishedAt, never "
            "updated_at). 3. Job criteria: Senior or above, US remote, no degree required, pay floor $150K, contract roles about $75/hr or more (Rodney approved Dec 5 2026) (a posted "
            "range whose top is under $150K, or an hourly top under $75, fails; no posted range is not a fail), no intro video.\n"
            f"Write {out_dir}/{slug}.tsv with header {chr(9).join(PREP_FIELDS)} and one row per role. verdict is one of "
            "live-fit, live-unfit, dead, unknown. live-unfit needs a short quote from the posting in evidence. dead needs "
            "the HTTP status or the API result. When unsure use unknown.\n"
            "4. For live-fit roles with required free-text questions, why-join answers, or cover letters, draft "
            "2 to 4 sentence truthful answers from base.txt, application_answers.md, and "
            "config/application_reference_answers.md (inspiration only, never copy verbatim, never reuse the "
            "FormerCo why-join text for another company; lead with company-specific mission fit, quantify "
            "impact, short plain voice; no invented metrics, no business entity names, no protected products, no address) into "
            f"{out_dir}/{slug}-answers.md.\n"
            "Do not apply, submit, send, message, or sign in anywhere. Do not open Chrome. Do not edit the backlog "
            "files; econ_supply.py merges your TSV.\n\nRoles:\n" + rows)
        spec = ot._spec(
            slug=slug, title=f"Apply prep: {len(batch)} {lane} backlog roles", purpose="Nov 24 2026 idle root cause: "
            "runnable economic work for Mini lanes; prep Instinct and Dots apply backlog rows",
            outcome="liveness, publish date and criteria verdict per role, answer drafts for live fits",
            verify=f"{out_dir}/{slug}.tsv exists with one row per role and a valid verdict", estimate=30,
            keys=[slug], source="econ_supply.py apply-prep", extra=work, category="analysis", lane="headless",
            model="gpt-6.2-sol", area="Revenue", value="B", kind="system")
        if dry_run:
            ids.append(slug)
            continue
        staged = ot.stage_specs(q, [spec], 30, log or (lambda *a: None), False)
        if not staged:
            break
        try:
            ot.promote_staged(q, log or (lambda *a: None), False, staged)
        except Exception:  # noqa: BLE001
            pass
        for _, r in batch:
            st.setdefault("urls", {})[r["url"]] = {"slug": slug, "at": stamp}
        ids.append(staged[0].get("id") or slug)
    if ids and not dry_run:
        _save_prep_state(q, st)
    return ids


def merge_apply_prep(q, dry_run=False):
    """Mark dead and clearly unfit backlog rows closed from finished prep TSVs. Live-fit and unknown stay pending."""
    q = Path(q)
    verdicts = {}
    for f in sorted((q / PREP_OUT).glob("*.tsv")) if (q / PREP_OUT).is_dir() else []:
        try:
            for r in csv.DictReader(open(f, encoding="utf-8", errors="replace"), delimiter="\t"):
                v = (r.get("verdict") or "").strip().lower()
                if r.get("url") and v in ("dead", "live-unfit") and ((r.get("evidence") or "").strip()):
                    verdicts[r["url"].strip()] = (v, (r.get("reason") or "").strip()[:80], f.stem)
        except OSError:
            continue
    changed = 0
    for _, rel in PREP_BACKLOGS:
        p = q / rel
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        if not lines:
            continue
        head = lines[0].split("\t")
        if "url" not in head or "status" not in head:
            continue
        iu, ist = head.index("url"), head.index("status")
        new = [lines[0]]
        for line in lines[1:]:
            cells = line.split("\t")
            cells += [""] * (len(head) - len(cells))
            hit = verdicts.get(cells[iu].strip())
            if hit and not _DONE_STATUS.match(cells[ist].strip()):
                v, why, src = hit
                cells[ist] = (f"closed: posting gone ({src})" if v == "dead" else f"skip: unfit {why} ({src})").replace("\t", " ")
                changed += 1
            new.append("\t".join(cells))
        if changed and not dry_run:
            tmp = p.with_suffix(".tmp")
            tmp.write_text("\n".join(new) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
            tmp.replace(p)
    return changed


# ---------------------------------------------------------------- rotation
def cooldown_h(s, rec, plan):
    """Feeds: own cooldown_h (staggered new feeds) or the plan default; 2 h after a run that yielded qualified items."""
    if s["kind"] != "feed":
        return plan["scout_cooldown_h"]
    base = float(s.get("cooldown_h", plan["feed_cooldown_h"]))
    if s.get("id") == "ES-FUNDED-OTHER-ATS" and int(rec.get("zero_runs") or 0) >= ZERO_PAUSE_AFTER:
        return max(base, ZERO_PAUSE_H)
    if int(rec.get("last_qualified", 0) or 0) > 0:
        return min(base, YIELD_COOLDOWN_H)
    return base


def next_strategy(st, plan, now, codex_ok=True, kind=None, skip_negatives=None):
    # t1224u: scouts go least-recently-run first, so never-tried strategies run before reruns of exhausted ones.
    # t1251u: when picking scouts, prefer consulting / buyer / sponsor / partner angles over exhausted job boards.
    order = list(STRATEGIES)
    if kind == "scout":
        order.sort(key=lambda x: (
            0 if x.get("family") in NONJOB_FAMILIES else 1,
            st.get("strategies", {}).get(x["id"], {}).get("last_run", 0),
        ))
    skip_negatives = skip_negatives or set()
    for s in order:
        if s["kind"] == "scout" and not codex_ok:
            continue
        if kind and s["kind"] != kind:
            continue
        rec = st.get("strategies", {}).get(s["id"], {})
        query = str(rec.get("last_query") or "")
        # Stateful feeds may continue with a new query; skip only the exact failed angle.
        if s["id"] in STATEFUL_FEEDS:
            blocked = (s["id"], query) in skip_negatives and query
        else:
            blocked = (s["id"], query) in skip_negatives or (s["id"], "") in skip_negatives
        if blocked:
            continue
        if now - rec.get("last_run", 0) >= cooldown_h(s, rec, plan) * 3600:
            return s
    return None


def schedule(st, plan, start, end, step_sec=1800):
    """Which feed a supply-low check would run at each 30-min check (simulated; one feed per check)."""
    sim = json.loads(json.dumps(st))
    out = []
    t = start
    while t <= end:
        s = next_strategy(sim, plan, t, codex_ok=False, kind="feed")
        out.append((now_et(t).strftime("%H:%M"), s["id"] if s else "none"))
        if s:
            rec = sim.setdefault("strategies", {}).setdefault(s["id"], {})
            rec["last_run"] = t
        t += step_sec
    return out


def run_strategy(q, s, st, now, dry_run=False, log=None):
    rec = st.setdefault("strategies", {}).setdefault(s["id"], {"runs": 0, "yield": 0})
    if s["kind"] == "feed":
        try:
            res = FEEDS[s["id"]](q, dry_run=dry_run, st=rec) if s["id"] in STATEFUL_FEEDS else FEEDS[s["id"]](q, dry_run=dry_run)
        except Exception as e:  # noqa: BLE001
            res = {"error": f"{type(e).__name__}: {e}"[:200], "yield": 0}
        found = int(res.get("new_leads", 0) or 0) + int(res.get("qualified", 0) or 0)
        if found > 0:
            # t1251u: stage the follow-up immediately; do not wait for a 4 h qualify gate.
            qrec = st["strategies"].setdefault(QUALIFY_BUYER["id"], {"runs": 0, "yield": 0})
            res["followup_ticket"] = stage_scout(q, QUALIFY_BUYER, dry_run, log)
            if not dry_run:
                qrec["last_run"] = now
                qrec["runs"] += 1
    else:
        ids = stage_scout(q, s, dry_run, log)
        res = {"staged": ids, "yield": len(ids)}
    if not dry_run:
        rec["last_run"] = now
        rec["runs"] = rec.get("runs", 0) + 1
        rec["yield"] = rec.get("yield", 0) + int(res.get("yield", 0) or 0)
        rec["last_qualified"] = int(res.get("qualified", 0) or 0)
        rec["last_result"] = json.dumps(res)[:300]
        rec["last_query"] = str(res.get("query") or rec.get("last_query") or "")
        if int(res.get("qualified", 0) or 0) or int(res.get("yield", 0) or 0) or int(res.get("new_leads", 0) or 0):
            rec["zero_runs"] = 0
        else:
            rec["zero_runs"] = int(rec.get("zero_runs") or 0) + 1
            if not res.get("error"):
                log_negative(q, s["id"], s.get("kind") or "", rec.get("last_query") or "",
                             res.get("reason") or "zero yield")
    return res



LAUNCH_STALL_SEC = 30 * 60


def recent_launches(q, now=None, window=LAUNCH_STALL_SEC):
    """t1224u: job launches in the last `window` seconds: Codex launches (dispatch/codex-launches.tsv) plus Claude
    window jobs (claude/<task> folders created in the window). Returns None when no launch log exists."""
    q = Path(q)
    now = time.time() if now is None else now
    n, seen = 0, False
    p = q / "dispatch" / "codex-launches.tsv"
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
        seen = True
    except OSError:
        lines = []
    for line in lines:
        try:
            t = dt.datetime.strptime(line.split("\t", 1)[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET).timestamp()
        except ValueError:
            continue
        if now - window <= t <= now + 60:
            n += 1
    cdir = q / "claude"
    if cdir.is_dir():
        seen = True
        for d in cdir.iterdir():
            try:
                if d.name.startswith("T-") and now - window <= d.stat().st_mtime <= now + 60:
                    n += 1
            except OSError:
                continue
    return n if seen else None


def diagnose(exe, delta, plan, hours, pace):
    causes = []
    if exe["total_min"] < plan["floor_exec_min"]:
        if exe["gated"] and pace and not pace[0]:
            causes.append(f"supply-gated: {exe['gated']} economic tickets held by Codex pace ({pace[1]})")
        else:
            causes.append(f"supply-low: {exe['total_min']} executable economic min < floor {plan['floor_exec_min']}")
    outputs = delta.get("verified_econ_tickets", 0) + delta.get("sent_ledger_rows", 0) + \
        delta.get("instinct_rows", 0) + delta.get("dots_rows", 0) + delta.get("buyer_leads", 0) + delta.get("funded_companies", 0)
    want = plan["progress_per_hour"] * hours
    if hours >= 0.4 and outputs < want:
        causes.append(f"output-low: {outputs} verified economic outputs in {hours:.1f} h < plan {want:.1f}")
    return causes, outputs, want


def log_row(q, row):
    p = Path(q) / "funnels" / "econ-supply.tsv"
    new = not p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        if new:
            fh.write("when_et\texec_econ_n\texec_econ_min\tby_lane\tgated\toutputs\tplan\tcauses\taction\tstrategy\tresult\n")
        fh.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in row) + "\n")


FAST_SCOUT_COOLDOWN_H = 6.0  # idle_cause / supply-low uses this scout cooldown instead of 20 h
SCOUT_EST_MIN = 30
MAX_SCOUTS_PER_CHECK = 16  # safety bound, not a recovery cap; sizing is unused slots + deficit
NONJOB_FAMILIES = ("consulting", "buyer-demand", "sponsorship", "partnerships", "distribution")
NEG_REL = "funnels/negative-results.tsv"
NEG_FIELDS = ("when", "strategy", "source", "query", "reason")
NEG_MAX_AGE_H = 24.0


def scouts_for_capacity(exe, plan, pace_ok, unused_slots, causes):
    """How many new-strategy scouts to stage this check.

    No fixed cap of 3. Returns 0 when no cause fired or economic quota is held
    (feeds still run in check(); the ~12% recovery reserve is unchanged).
    Otherwise scale with the executable-minutes deficit (30 min/scout) and
    unused Mini lane slots, at least 1 so a launch-stall still rotates.
    """
    if not causes:
        return 0
    if not pace_ok:
        return 0
    floor = int(plan.get("floor_exec_min", 180) or 180)
    have = int((exe or {}).get("total_min") or 0)
    deficit = max(0, floor - have)
    n = max((deficit + SCOUT_EST_MIN - 1) // SCOUT_EST_MIN, int(unused_slots or 0), 1)
    return min(n, MAX_SCOUTS_PER_CHECK)


def unused_exec_slots(q):
    """Free Mini execution slots (overnight concurrency minus live headless pids). 0 if unknown."""
    cap = 0
    try:
        import overnight_topup as ot
        cap = int(float(ot.overnight_concurrency(q) or 0))
    except Exception:  # noqa: BLE001
        cap = 0
    if cap <= 0:
        return 0
    running = 0
    try:
        import capacity_guardian as cg
        running = int(cg._count_lane_pids(Path(q), "headless") or 0)
    except Exception:  # noqa: BLE001
        running = 0
    return max(0, cap - running)


def _neg_path(q):
    return Path(q) / NEG_REL


def log_negative(q, strategy, source, query, reason, when=None):
    p = _neg_path(q)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    when = when or now_et().strftime("%Y-%m-%d %H:%M ET")
    with p.open("a", encoding="utf-8") as fh:
        if new:
            fh.write("\t".join(NEG_FIELDS) + "\n")
        row = [when, strategy or "", source or "", query or "", (reason or "zero yield")[:300]]
        fh.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in row) + "\n")


def recent_negatives(q, now=None, max_age_h=NEG_MAX_AGE_H):
    """Set of (strategy_id, query) for zero-yield angles in the last max_age_h hours."""
    p = _neg_path(q)
    out = set()
    now = time.time() if now is None else now
    try:
        rows = list(csv.DictReader(p.open(encoding="utf-8", errors="replace"), delimiter="\t"))
    except OSError:
        return out
    for r in rows:
        when = (r.get("when") or "").strip()
        ts = None
        for fmt in ("%Y-%m-%d %H:%M ET", "%Y-%m-%d %H:%M"):
            try:
                ts = dt.datetime.strptime(when.replace(" ET", ""), fmt.replace(" ET", "")).replace(tzinfo=ET).timestamp()
                break
            except ValueError:
                continue
        if ts is not None and now - ts > max_age_h * 3600:
            continue
        sid = (r.get("strategy") or "").strip()
        if sid:
            out.add((sid, (r.get("query") or "").strip()))
    return out


def check(q, now=None, force=False, dry_run=False, log=None, max_rotations=2, fast_scouts=False, unused_slots=None):
    """One self-correction pass. Rate-limited to CHECK_EVERY_SEC unless force. fast_scouts (t1169u): idle capacity
    with economic Codex allocation open may rerun a scout strategy after FAST_SCOUT_COOLDOWN_H instead of 20 h."""
    q = Path(q)
    now = time.time() if now is None else now
    st = load_state(q)
    if not force and now - st.get("last_check", 0) < CHECK_EVERY_SEC:
        return {"skipped": "rate-limited"}
    plan = load_plan(q)
    if fast_scouts:
        plan["scout_cooldown_h"] = min(float(plan.get("scout_cooldown_h", 20.0)), FAST_SCOUT_COOLDOWN_H)
    try:
        import codex_quota
        pace = codex_quota.budget_allows(q, 1, economic=True)
    except Exception:  # noqa: BLE001
        pace = (True, "unknown")
    exe = executable_econ(q, pace=pace)
    counters = progress_counters(q)
    hours = (now - st.get("last_check", 0)) / 3600 if st.get("last_check") else 0.0
    delta = progress_delta(st.get("baseline"), counters)
    causes, outputs, want = diagnose(exe, delta, plan, hours, pace)
    try:
        launched = recent_launches(q, now)
    except Exception:  # noqa: BLE001
        launched = None
    if launched == 0:
        causes.append("launch-stall: 0 job launches in the last 30 min")
    if not fast_scouts and any(c.startswith(("supply-low", "launch-stall")) for c in causes):
        # t1224u: supply collapse or a launch stall rotates into fresh scouts immediately (6 h cooldown, up to 3).
        fast_scouts = True
        plan["scout_cooldown_h"] = min(float(plan.get("scout_cooldown_h", 20.0)), FAST_SCOUT_COOLDOWN_H)
    actions = []
    if causes:
        codex_ok = bool(pace and pace[0])
        if not codex_ok:
            try:
                import codex_quota
                codex_ok = bool(codex_quota.budget_allows(q, 1, economic=True)[0])
            except Exception:  # noqa: BLE001
                pass
        # One no-AI feed per check so the staggered cooldowns leave a feed for every 30-min check overnight,
        # then as many scouts as unused capacity and the deficit justify (quota reserve still applies).
        negatives = recent_negatives(q, now)
        f = next_strategy(st, plan, now, kind="feed", skip_negatives=negatives)
        if f:
            actions.append(("feed", f["id"], run_strategy(q, f, st, now, dry_run=dry_run, log=log)))
        if unused_slots is None:
            try:
                unused_slots = unused_exec_slots(q)
            except Exception:  # noqa: BLE001
                unused_slots = 0
        n_scouts = scouts_for_capacity(exe, plan, codex_ok, unused_slots, causes)
        if not fast_scouts:
            n_scouts = min(n_scouts, 1) if n_scouts else 0
        # supply-low / launch-stall already set fast_scouts True above, so n_scouts stays scaled.
        for _ in range(n_scouts if max_rotations > 1 else 0):
            sc = next_strategy(st, plan, now, codex_ok=codex_ok, kind="scout", skip_negatives=negatives)
            if not sc:
                break
            actions.append(("scout", sc["id"], run_strategy(q, sc, st, now, dry_run=dry_run, log=log)))
            st.setdefault("strategies", {}).setdefault(sc["id"], {})["last_run"] = now
            # a just-logged negative should not block later scouts this pass
            negatives = recent_negatives(q, now)
        if exe["total_min"] < plan["floor_exec_min"] and codex_ok:
            try:
                prep = stage_apply_prep(q, dry_run=dry_run, log=log)
            except Exception as e:  # noqa: BLE001
                prep = [f"error {type(e).__name__}: {e}"[:120]]
            if prep:
                actions.append(("prep", "ES-APPLY-PREP", {"staged": prep, "yield": len(prep)}))
        if not actions:
            actions.append(("none", "all strategies cooling down", {}))
    try:
        merged = merge_apply_prep(q, dry_run=dry_run)
        if merged:
            actions.append(("merge", "ES-APPLY-PREP", {"closed_rows": merged}))
    except Exception:  # noqa: BLE001
        pass
    by_lane = ",".join(f"{k}={v['n']}/{v['min']}m" for k, v in sorted(exe["lanes"].items()))
    when = now_et(now).strftime("%Y-%m-%d %H:%M ET")
    if not dry_run:
        for kind, sid, res in actions or [("none", "", {})]:
            log_row(q, [when, exe["total"], exe["total_min"], by_lane, exe["gated"], outputs, f"{want:.1f}",
                        "; ".join(causes) or "ok", kind, sid, json.dumps(res)[:400]])
        st["last_check"] = now
        st["baseline"] = counters
        st["last"] = {"when": when, "exec": exe["total"], "exec_min": exe["total_min"], "by_lane": by_lane,
                      "outputs": outputs, "plan": round(want, 1), "causes": causes,
                      "actions": [(k, s) for k, s, _ in actions]}
        save_state(q, st)
    claude = {}
    try:
        import claude_feed
        when_dt = now_et(now)
        claude = claude_feed.check(q, now=when_dt, dry_run=dry_run, log=log)
        if claude.get("action") not in (None, "stocked", "outside-window"):
            actions.append(("claude-feed", "CLAUDE-FEED", {k: claude[k] for k in ("action", "ready_econ_min", "staged_min", "promoted") if k in claude}))
        elif claude.get("error"):
            actions.append(("claude-feed", "CLAUDE-FEED", {"error": claude["error"]}))
    except Exception as e:  # noqa: BLE001
        claude = {"error": f"{type(e).__name__}: {e}"[:200]}

    return {"when": when, "exec": exe, "delta": delta, "outputs": outputs, "plan": want, "causes": causes,
            "actions": actions, "claude_feed": claude}


def status_line(q):
    st = load_state(q)
    last = st.get("last") or {}
    if not last:
        return "Econ supply: no check yet"
    return (f"Econ supply ({last['when']}): executable economic {last['exec']} tickets / {last['exec_min']} min "
            f"[{last['by_lane']}]; verified outputs since prior check {last['outputs']} vs plan {last['plan']}; "
            f"causes: {'; '.join(last['causes']) or 'none'}; actions: "
            f"{', '.join(s for _, s in last['actions'] if s) or 'none'}")


def compare_and_correct(q, dry_run=False, log=None, now=None):
    """Unattended 1 AM / 3:30 / 5 AM hook: compare verified economic progress to
    state/overnight-forecast.json, and when Mini executable supply is under the
    floor, run check(force) so an alternative (non-job-first) strategy starts now.
    """
    q = Path(q)
    import overnight_forecast as of
    plan = load_plan(q)
    try:
        import codex_quota
        pace = codex_quota.budget_allows(q, 1, economic=True)
    except Exception:  # noqa: BLE001
        pace = (True, "unknown")
    exe = executable_econ(q, pace=pace)
    counters = progress_counters(q)
    comparison = of.format_comparison(q, actual={
        "economic_actions": {"count": f"{exe.get('total', 0)} tickets / {exe.get('total_min', 0)} executable min"},
    })
    under = int(exe.get("total_min") or 0) < int(plan.get("floor_exec_min") or 180)
    out = {
        "comparison": comparison,
        "under_floor": under,
        "exec_min": exe.get("total_min"),
        "exec": exe.get("total"),
        "floor": plan.get("floor_exec_min"),
        "counters": counters,
        "check": None,
    }
    if under:
        out["check"] = check(q, now=now, force=True, dry_run=dry_run, log=log, fast_scouts=True)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--self-correct", action="store_true",
                    help="compare overnight-forecast.json and force a rotation when supply is under the floor")
    ap.add_argument("--run", help="run one strategy id now")
    ap.add_argument("--fast-scouts", action="store_true", help="t1169u: idle capacity, scout cooldown 6 h")
    ap.add_argument("--schedule", help="print the simulated feed rotation until HH:MM tomorrow, e.g. 05:00")
    a = ap.parse_args(argv)
    q = Path(a.queue).expanduser()
    if a.status:
        print(status_line(q))
        return 0
    if a.schedule:
        hh, mm = (int(x) for x in a.schedule.split(":"))
        n = now_et()
        end = (n + dt.timedelta(days=1 if (hh, mm) <= (n.hour, n.minute) else 0)).replace(hour=hh, minute=mm, second=0)
        st = load_state(q)
        nxt = n.replace(second=0, microsecond=0) + dt.timedelta(minutes=30 - n.minute % 30)
        for when, sid in schedule(st, load_plan(q), nxt.timestamp(), end.timestamp()):
            print(when, sid)
        return 0
    if a.self_correct:
        res = compare_and_correct(q, dry_run=a.dry_run)
        print(res.get("comparison") or "")
        print(json.dumps({k: res[k] for k in ("under_floor", "exec_min", "exec", "floor") if k in res}, default=str))
        if res.get("check"):
            print(json.dumps(res["check"], default=str)[:3000])
        return 0
    if a.run:
        st = load_state(q)
        res = run_strategy(q, BY_ID[a.run], st, time.time(), dry_run=a.dry_run)
        if not a.dry_run:
            save_state(q, st)
            log_row(q, [now_et().strftime("%Y-%m-%d %H:%M ET"), "", "", "", "", "", "", "manual run", BY_ID[a.run]["kind"],
                        a.run, json.dumps(res)[:400]])
        print(json.dumps(res, default=str))
        return 0
    res = check(q, force=a.force, dry_run=a.dry_run, fast_scouts=a.fast_scouts)
    print(json.dumps(res, default=str)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
