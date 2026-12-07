#!/usr/bin/env python3
"""Stage and forecast economically valuable non-outreach holiday work for Thu Nov 26 - Sun Nov 29, 2026."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

HOLIDAY_DAYS = ("2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29")
EXCLUDED_COMPANIES = ("Company-01", "Company-02", "Company-03", "Company-04", "Company-05", "Company-06", "Company-07", "Company-08", "Company-09 Studios", "Company-10")
EXCL_TEXT = ", ".join(EXCLUDED_COMPANIES) + ", Company-11, FormerCo, PartnerCo, Person-01, Person-02"

WORK_TYPES = (
    "research",
    "qualifying-applications",
    "product-improvements",
    "acquisition-prep",
    "conversion-analysis",
    "lead-discovery",
    "verification",
)

# Per-day catalog covering all 7 work types and all active agents (Codex, Claude, Instinct, Dots, plus Sat/Sun Gemini)
DAY_CATALOG = {
    "2026-11-26": [
        # Codex (4 tasks = 100 min)
        dict(agent="codex", work_type="research", slug="holiday-26-codex-research-pricing",
             title="Thanksgiving Research: benchmark AI & mobile dev tool pricing and buyer willingness to pay",
             area="Income", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-26 07:00",
             purpose="Benchmark 10 peer products/consultancies for Vouch, ScreenHawk, and fractional AI/iOS retainers.",
             outcome="evidence/report.tsv with 10 verified pricing benchmarks, gaps, and recommended positioning.",
             extra="No outreach, no posts, no purchases. Exclude " + EXCL_TEXT + "."),
        dict(agent="codex", work_type="product-improvements", slug="holiday-26-codex-product-vouch-tests",
             title="Thanksgiving Product: Vouch onboarding reliability and regression test PR",
             area="Vouch", model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
             not_before="2026-11-26 07:30",
             purpose="Harden Vouch error handling and add missing automated tests in rodneyg/vouch.",
             outcome="One small focused PR on rodneyg/vouch (5-part PR format, never merge) + evidence/report.tsv.",
             extra="No public promotion, no merge unless green-CI standing rule applies; SafeDose/Phantom never promoted."),
        dict(agent="codex", work_type="conversion-analysis", slug="holiday-26-codex-conversion-funnels",
             title="Thanksgiving Conversion: audit apply form blockers and lead-to-reply dropoff",
             area="Income", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-26 08:00",
             purpose="Analyze handoffs/form-blockers.tsv, sent-ledger.tsv, and apply.tsv outcomes to quantify dropoff fixes.",
             outcome="evidence/report.tsv ranking top 5 conversion bottlenecks with verified counts and code fixes.",
             extra="Read-only on sent records; zero sends, zero posts."),
        dict(agent="codex", work_type="lead-discovery", slug="holiday-26-codex-leads-hn-github",
             title="Thanksgiving Lead Discovery: qualify 12 consulting buyers from HN and GitHub",
             area="Income", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-26 08:30",
             purpose="Find 12 verified consulting buyers (AI/iOS/full-stack) with public evidence URLs and business emails.",
             outcome="evidence/report.tsv with 12 verified leads queued for Mon Nov 30 review; outreach_sent=0.",
             extra="Zero sends on Thu-Sun; exclude " + EXCL_TEXT + "."),
        # Claude (3 tasks = 90 min)
        dict(agent="claude", work_type="qualifying-applications", slug="holiday-26-claude-qualify-ats-roles",
             title="Thanksgiving Qualifying Jobs: source and pre-screen fresh US-remote Senior+ roles ($170K+)",
             area="Jobs", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-26 07:00",
             purpose="Probe Greenhouse/Lever/Ashby public boards for roles meeting no-degree, $170K+, US remote, Senior+, no intro video, no required address/phone.",
             outcome="evidence/report.tsv with verified passing roles and exact exclusion/PII checks.",
             extra="Never include " + EXCL_TEXT + "."),
        dict(agent="claude", work_type="acquisition-prep", slug="holiday-26-claude-acq-prep-vouch",
             title="Thanksgiving Acquisition Prep: Vouch launch checklist, directory packets, and onboarding copy",
             area="Distribution", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-26 07:30",
             purpose="Prepare ready-to-review directory submission packets and conversion copy upgrades for Vouch.",
             outcome="evidence/report.tsv with audited listing fields and copy; zero public posts or submissions.",
             extra="Do not promote SafeDose or Phantom. Do not post."),
        dict(agent="claude", work_type="verification", slug="holiday-26-claude-verify-done-tasks",
             title="Thanksgiving Verification: independent audit of 6 completed revenue and apply tasks",
             area="System", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-26 08:00",
             purpose="Re-verify 6 completed ~/T-* folders for RESULT.md claims, VERIFY.sh rigor, and dash-free outputs.",
             outcome="evidence/report.tsv listing verified status and any missed gaps.",
             extra="Read-only outside this folder; no sends."),
        # Instinct (2 tasks = 30 min)
        dict(agent="instinct", work_type="qualifying-applications", slug="handoff-instinct-holiday-apply-1126",
             title="Thanksgiving Instinct: qualifying Lever/Workday applications + cloud-browser role discovery",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-26 09:00", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 26): in your cloud browser, find and verify 5 fresh US-remote Senior+ roles "
                 "(no degree required, $170K+ floor, no intro video, no required street address or phone). "
                 "Never Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11. "
                 "Do not send person-to-person messages or posts."
             )),
        dict(agent="instinct", work_type="lead-discovery", slug="handoff-instinct-holiday-leads-1126",
             title="Thanksgiving Instinct: cloud-browser qualified consulting buyer discovery",
             area="Income", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-26 11:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday non-outreach task (Nov 26): in your cloud browser, discover 5 startups actively seeking contract AI or mobile help "
                 "with public buyer URLs and official public business emails. Never Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, "
                 "Company-07, Company-08, Company-09 Studios, Company-10, FormerCo, PartnerCo, Person-01, Person-02. Do not send any email or DM."
             )),
        # Dots (2 tasks = 30 min)
        dict(agent="dots", work_type="qualifying-applications", slug="handoff-dots-holiday-apply-1126",
             title="Thanksgiving Dots: qualifying Ashby captcha applications + browser role verification",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-26 09:30", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 26): verify 5 candidate US-remote Senior+ job URLs in a clean browser check "
                 "(prefer a clean isolated browser; fall back to regular Chrome only if that profile is blocked by auth). Confirm open status, $170K+ floor, no required street address/phone, no intro video, "
                 "and exclude Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11."
             )),
        dict(agent="dots", work_type="verification", slug="handoff-dots-holiday-verify-1126",
             title="Thanksgiving Dots: live browser verification of Vouch & ScreenHawk conversion flows",
             area="Vouch", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-26 12:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday verification task (Nov 26): verify https://vouch.exampleowner.com/ and https://screenhawk.exampleowner.com/ "
                 "load cleanly, CTAs route properly, and no console errors appear (prefer a clean isolated browser; no posts, no purchases, no sends)."
             )),
    ],
    "2026-11-27": [
        # Codex (4 tasks = 100 min)
        dict(agent="codex", work_type="qualifying-applications", slug="holiday-27-codex-ats-probe-batch",
             title="Black Friday Qualifying Jobs: probe public ATS boards and stage clean Greenhouse batch",
             area="Jobs", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-27 07:00",
             purpose="Discover fresh US-remote Senior+ ATS postings ($170K+, no degree, no intro video, no address/phone) for apply_stager.",
             outcome="evidence/report.tsv with verified passing roles; exclude " + EXCL_TEXT + ".",
             extra="No applications to excluded companies."),
        dict(agent="codex", work_type="product-improvements", slug="holiday-27-codex-product-safedose-fix",
             title="Black Friday Product: SafeDose calculation & test suite hardening PR (no promotion)",
             area="SafeDose", model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
             not_before="2026-11-27 07:30",
             purpose="Run tests and fix one real edge case or missing test in rodneyg/SafeDose.",
             outcome="One small focused PR on rodneyg/SafeDose (5-part format, never merge) + evidence/report.tsv.",
             extra="Internal code/tests only; NEVER promote SafeDose publicly."),
        dict(agent="codex", work_type="acquisition-prep", slug="holiday-27-codex-acq-prep-screenhawk",
             title="Black Friday Acquisition Prep: ScreenHawk listing assets, FAQ, and funnel checklist",
             area="Distribution", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-27 08:00",
             purpose="Audit ScreenHawk site, CWS listing copy, and directory submission readiness into an actionable prep packet.",
             outcome="evidence/report.tsv with audited assets and ready-to-approve drafts; zero public posts or sends.",
             extra="No public posts, no spends, no SafeDose/Phantom promotion."),
        dict(agent="codex", work_type="verification", slug="holiday-27-codex-verify-offer-ledger",
             title="Black Friday Verification: audit offered_slots, sent-ledger, and hold completeness",
             area="System", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-27 08:30",
             purpose="Run hold_resolver --audit-holds and offered_slots check (read-only) and verify zero unguarded clashes or incomplete holds.",
             outcome="evidence/report.tsv with audit counts and recommended hold completions.",
             extra="Read-only; zero sends."),
        # Claude (3 tasks = 90 min)
        dict(agent="claude", work_type="lead-discovery", slug="holiday-27-claude-leads-producthunt-gh",
             title="Black Friday Lead Discovery: qualify 12 SaaS & AI founders needing mobile/AI build help",
             area="Income", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-27 07:00",
             purpose="Discover 12 fresh buyer leads with public evidence of need and official contact URLs for Mon Nov 30.",
             outcome="evidence/report.tsv with 12 verified leads; outreach_sent=0; exclude " + EXCL_TEXT + ".",
             extra="Zero sends on Fri Nov 27."),
        dict(agent="claude", work_type="conversion-analysis", slug="holiday-27-claude-conversion-outreach-roi",
             title="Black Friday Conversion: analyze Nov 18-25 outreach response rates by hook and vertical",
             area="Income", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-27 07:30",
             purpose="Correlate sent-ledger.tsv and email-reply-sla.tsv to identify top-converting subject/hook patterns for Mon Nov 30.",
             outcome="evidence/report.tsv ranking hooks by verified reply rate; zero sends.",
             extra="Read-only; no PII."),
        dict(agent="claude", work_type="research", slug="holiday-27-claude-research-cws-channels",
             title="Black Friday Research: top Chrome extension & SaaS buyer communities with active demand",
             area="Distribution", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-27 08:00",
             purpose="Research 10 high-intent newsletters, directories, and niche forums for Vouch and ScreenHawk.",
             outcome="evidence/report.tsv with verified submission rules, cost=$0 tiers, and links; zero posts.",
             extra="No posts, no spends, no SafeDose/Phantom promotion."),
        # Instinct (2 tasks = 30 min)
        dict(agent="instinct", work_type="qualifying-applications", slug="handoff-instinct-holiday-apply-1127",
             title="Black Friday Instinct: qualifying Lever/Workday applications + cloud-browser role discovery",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-27 09:00", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 27): in your cloud browser, discover 5 fresh US-remote Senior+ roles "
                 "(no degree, $170K+ floor, no intro video, no required street address or phone). "
                 "Exclude Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11. No messages or posts."
             )),
        dict(agent="instinct", work_type="research", slug="handoff-instinct-holiday-research-1127",
             title="Black Friday Instinct: cloud-browser competitor & pricing verification",
             area="Income", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-27 11:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday research task (Nov 27): verify current public pricing pages and onboarding gates for 5 direct competitors "
                 "of Vouch and ScreenHawk in your cloud browser. Report verified URLs and tiers without posting or buying."
             )),
        # Dots (2 tasks = 30 min)
        dict(agent="dots", work_type="qualifying-applications", slug="handoff-dots-holiday-apply-1127",
             title="Black Friday Dots: qualifying Ashby captcha applications + form-blocker check",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-27 09:30", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 27): inspect 5 public ATS job forms in a clean browser check (prefer a clean isolated browser) "
                 "and flag any requiring street address, phone, or intro video. Exclude Company-01, Company-02, Company-03, Company-04, Company-05, "
                 "Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11."
             )),
        dict(agent="dots", work_type="acquisition-prep", slug="handoff-dots-holiday-acq-1127",
             title="Black Friday Dots: audit 5 directory submission pages for Vouch/ScreenHawk",
             area="Distribution", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-27 12:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday prep task (Nov 27): inspect 5 free software directories for Vouch and ScreenHawk (never SafeDose or Phantom) "
                 "and list exact required submission fields and review wait times. Do not submit or post."
             )),
    ],
    "2026-11-28": [
        # Codex (4 tasks = 100 min)
        dict(agent="codex", work_type="product-improvements", slug="holiday-28-codex-product-phantom-tests",
             title="Saturday Product: Phantom test suite & edge-case PR (never merge, no promo)",
             area="Phantom", model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
             not_before="2026-11-28 07:00",
             purpose="Run tests/build in rodneyg/Phantom and fix one real bug or test gap in a small PR.",
             outcome="One small focused PR on rodneyg/Phantom (5-part format, NEVER merge Phantom PRs) + evidence/report.tsv.",
             extra="NEVER merge Phantom Audio Lab PRs; NEVER promote Phantom publicly."),
        dict(agent="codex", work_type="lead-discovery", slug="holiday-28-codex-leads-wcag-shopify",
             title="Saturday Lead Discovery: qualify 12 public accessibility/performance buyer leads for Mon Nov 30",
             area="Income", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-28 07:30",
             purpose="Verify 12 public sites with concrete WCAG/tap-target/mobile issues and published business contacts.",
             outcome="evidence/report.tsv with 12 verified leads ready for Monday outreach; outreach_sent=0.",
             extra="Zero sends on Sat Nov 28; exclude " + EXCL_TEXT + "."),
        dict(agent="codex", work_type="research", slug="holiday-28-codex-research-ats-sources",
             title="Saturday Research: expand public ATS company feed for US-remote $170K+ engineering roles",
             area="Jobs", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-28 08:00",
             purpose="Find 15 new high-comp US-remote engineering employers on Greenhouse/Lever/Ashby/Workable/Rippling.",
             outcome="evidence/report.tsv with 15 verified careers URLs; exclude " + EXCL_TEXT + ".",
             extra="No applications to excluded companies."),
        dict(agent="codex", work_type="conversion-analysis", slug="holiday-28-codex-conversion-site-ux",
             title="Saturday Conversion: audit Vouch & ScreenHawk landing page funnel friction",
             area="Distribution", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-28 08:30",
             purpose="Check live HTML/JS/CSS, load timing, CTA clarity, and mobile responsiveness on Vouch and ScreenHawk.",
             outcome="evidence/report.tsv with prioritized conversion fixes; no posts, no purchases.",
             extra="Never promote SafeDose or Phantom."),
        # Claude (3 tasks = 90 min)
        dict(agent="claude", work_type="acquisition-prep", slug="holiday-28-claude-acq-monday-pack",
             title="Saturday Acquisition Prep: stage Monday Nov 30 outreach briefs & reply-ready packets",
             area="Income", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-28 07:00",
             purpose="Validate candidate contacts, exclude any prior sent/bounced/excluded domains, and prepare Mon Nov 30 send packets.",
             outcome="evidence/report.tsv with verified Mon Nov 30 packets; zero sends executed.",
             extra="Zero sends on Sat Nov 28; exclude " + EXCL_TEXT + "."),
        dict(agent="claude", work_type="product-improvements", slug="holiday-28-claude-product-vouch-audit",
             title="Saturday Product: audit rodneyg/vouch security, accessibility, and test coverage gaps",
             area="Vouch", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-28 07:30",
             purpose="Inspect rodneyg/vouch code and tests for concrete bugs, edge cases, and conversion blockers.",
             outcome="evidence/report.tsv listing file:line findings and exact test specs.",
             extra="No merge, no public promotion."),
        dict(agent="claude", work_type="verification", slug="holiday-28-claude-verify-holiday-outputs",
             title="Saturday Verification: verify Thu-Fri holiday task outputs and PR CI checks",
             area="System", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-28 08:00",
             purpose="Audit completed Thu Nov 26 and Fri Nov 27 task outputs and check PR CI status for any open PRs.",
             outcome="evidence/report.tsv with independent pass/fail checks.",
             extra="Do not merge Phantom Audio Lab or SAFE PRs."),
        # Instinct (2 tasks = 30 min)
        dict(agent="instinct", work_type="qualifying-applications", slug="handoff-instinct-holiday-apply-1128",
             title="Saturday Instinct: qualifying Lever/Workday applications + cloud-browser role discovery",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-28 09:00", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 28): in your cloud browser, qualify 5 fresh US-remote Senior+ roles "
                 "(no degree, $170K+, no intro video, no required street address/phone). Exclude Company-01, Company-02, Company-03, "
                 "Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11. Zero messages or posts."
             )),
        dict(agent="instinct", work_type="conversion-analysis", slug="handoff-instinct-holiday-conv-1128",
             title="Saturday Instinct: cloud-browser check of signup & ATS dropoff points",
             area="Income", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-28 11:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday conversion task (Nov 28): test Vouch and ScreenHawk signup/install flows in your cloud browser "
                 "and list every friction point or broken link. No posts, no purchases, no sends."
             )),
        # Dots (2 tasks = 30 min)
        dict(agent="dots", work_type="qualifying-applications", slug="handoff-dots-holiday-apply-1128",
             title="Saturday Dots: qualifying Ashby captcha applications + browser role check",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-28 09:30", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 28): check 5 fresh ATS postings in a clean browser profile (prefer a clean isolated browser) "
                 "for open status, $170K+ floor, US remote, and no required street address/phone. Exclude Company-01, Company-02, Company-03, "
                 "Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11."
             )),
        dict(agent="dots", work_type="product-improvements", slug="handoff-dots-holiday-ux-1128",
             title="Saturday Dots: live UX smoke test of Vouch and ScreenHawk",
             area="Vouch", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-28 12:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday product QA task (Nov 28): run a clean browser smoke check on Vouch and ScreenHawk (prefer a clean isolated browser), "
                 "reporting exact layout/CTA/console issues. No posts, no sends, no purchases."
             )),
        # Gemini (2 tasks = 40 min; quota resets Sat 06:32 ET)
        dict(agent="gemini", work_type="research", slug="holiday-28-gemini-research-opps",
             title="Saturday Gemini Research: synthesize Nov 26-27 discovery outputs into ranked Monday queue",
             area="Income", model="gemini", lane="gemini", kind="gemini", category="analysis", estimate=20,
             not_before="2026-11-28 08:00",
             purpose="Read recent ~/T-*/evidence/ outputs and rank top leads & roles for Monday execution.",
             outcome="evidence/report.tsv with ranked top 15 opportunities; exclusions dropped.",
             extra="Read-only analysis inside this folder; zero sends or posts."),
        dict(agent="gemini", work_type="verification", slug="holiday-28-gemini-verify-prs",
             title="Saturday Gemini Verification: review open Vouch/SafeDose/Phantom PRs and test coverage",
             area="System", model="gemini", lane="gemini", kind="gemini", category="analysis", estimate=20,
             not_before="2026-11-28 08:30",
             purpose="Perform independent read-only review of recent product PRs and test gaps.",
             outcome="evidence/report.tsv with risk, findings, and missing tests.",
             extra="Analysis only; do not push or merge."),
    ],
    "2026-11-29": [
        # Codex (4 tasks = 100 min)
        dict(agent="codex", work_type="verification", slug="holiday-29-codex-verify-monday-readiness",
             title="Sunday Verification: pre-Monday readiness audit across regressions, slots, and Monday queue",
             area="System", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-29 07:00",
             purpose="Run regression suite, hold_resolver --audit-holds, offered_slots check, and verify Monday Nov 30 send queue.",
             outcome="evidence/report.tsv confirming green regressions, zero double-offers, and Monday queue readiness.",
             extra="Do not send outreach on Sunday."),
        dict(agent="codex", work_type="qualifying-applications", slug="holiday-29-codex-ats-monday-batch",
             title="Sunday Qualifying Jobs: probe fresh ATS boards and pre-stage Monday US-remote Senior+ roles",
             area="Jobs", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-29 07:30",
             purpose="Discover fresh Sunday/weekend postings meeting no-degree, $170K+, US remote, Senior+, no intro video, no address/phone.",
             outcome="evidence/report.tsv with verified Monday apply candidates; exclude " + EXCL_TEXT + ".",
             extra="No excluded companies."),
        dict(agent="codex", work_type="acquisition-prep", slug="holiday-29-codex-acq-monday-assets",
             title="Sunday Acquisition Prep: finalize Monday Vouch & ScreenHawk conversion and distribution packets",
             area="Distribution", model="gpt-6.2-sol", lane="headless", kind="economic", category="analysis", estimate=25,
             not_before="2026-11-29 08:00",
             purpose="Consolidate Thu-Sat acquisition audits into final Monday execution packets (no posts, no sends).",
             outcome="evidence/report.tsv with verified Monday action checklist; zero external writes.",
             extra="Do not post or promote SafeDose/Phantom."),
        dict(agent="codex", work_type="product-improvements", slug="holiday-29-codex-product-screenhawk-polish",
             title="Sunday Product: ScreenHawk test & conversion polish PR",
             area="Distribution", model="gpt-6.2-sol", lane="headless", kind="pr", category="code", estimate=25,
             not_before="2026-11-29 08:30",
             purpose="Run tests in rodneyg/ScreenHawk and fix one real UX/test gap in a small PR.",
             outcome="One small focused PR on rodneyg/ScreenHawk (5-part format) + evidence/report.tsv.",
             extra="No posts, no spends."),
        # Claude (3 tasks = 90 min)
        dict(agent="claude", work_type="lead-discovery", slug="holiday-29-claude-leads-monday-surge",
             title="Sunday Lead Discovery: qualify 12 fresh buyer leads ready for Monday Nov 30 outreach",
             area="Income", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-29 07:00",
             purpose="Find 12 verified consulting buyers with live URLs and published public emails for Monday Nov 30.",
             outcome="evidence/report.tsv with 12 verified leads; outreach_sent=0; exclude " + EXCL_TEXT + ".",
             extra="Zero sends on Sun Nov 29."),
        dict(agent="claude", work_type="conversion-analysis", slug="holiday-29-claude-conversion-weekly-review",
             title="Sunday Conversion: compile Thu-Sun conversion audit and Monday send-priority ranking",
             area="Income", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-29 07:30",
             purpose="Synthesize Thu-Sat conversion findings and rank Monday leads/hooks by expected reply rate.",
             outcome="evidence/report.tsv with ranked Monday conversion playbook; zero sends.",
             extra="Read-only."),
        dict(agent="claude", work_type="research", slug="holiday-29-claude-research-monday-targets",
             title="Sunday Research: verify Monday high-value consulting and engineering target accounts",
             area="Income", model="claude", lane="headless", kind="economic", category="analysis", estimate=30,
             not_before="2026-11-29 08:00",
             purpose="Research 10 high-fit target companies (funding, hiring pain, tech stack) for Monday outreach & apply.",
             outcome="evidence/report.tsv with verified URLs and evidence; exclude " + EXCL_TEXT + ".",
             extra="Zero sends, zero posts."),
        # Instinct (2 tasks = 30 min)
        dict(agent="instinct", work_type="qualifying-applications", slug="handoff-instinct-holiday-apply-1129",
             title="Sunday Instinct: qualifying Lever/Workday applications + cloud-browser role discovery",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-29 09:00", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 29): in your cloud browser, qualify 5 fresh US-remote Senior+ roles "
                 "(no degree, $170K+, no intro video, no required street address/phone). Exclude Company-01, Company-02, Company-03, "
                 "Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11. Zero messages or posts."
             )),
        dict(agent="instinct", work_type="lead-discovery", slug="handoff-instinct-holiday-leads-1129",
             title="Sunday Instinct: cloud-browser lead qualification for Monday Nov 30",
             area="Income", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-29 11:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday lead discovery task (Nov 29): in your cloud browser, verify 5 startups needing contract AI/mobile help "
                 "with public URLs and public business emails for Monday outreach. Exclude FormerCo, PartnerCo, Person-01, Person-02, "
                 "Company-01, Company-02, Company-03, Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10. Do not send anything today."
             )),
        # Dots (2 tasks = 30 min)
        dict(agent="dots", work_type="qualifying-applications", slug="handoff-dots-holiday-apply-1129",
             title="Sunday Dots: qualifying Ashby captcha applications + Monday queue check",
             area="Jobs", model="gpt-6.1-terra", lane="headless", kind="system", category="apply", estimate=15,
             not_before="2026-11-29 09:30", prefer_apply_batch=True,
             alt_body=(
                 "Holiday non-outreach task (Nov 29): verify 5 fresh ATS postings in a clean browser profile (prefer a clean isolated browser) "
                 "for open status, $170K+ floor, US remote, and no required street address/phone. Exclude Company-01, Company-02, Company-03, "
                 "Company-04, Company-05, Company-06, Company-07, Company-08, Company-09 Studios, Company-10, Company-11."
             )),
        dict(agent="dots", work_type="verification", slug="handoff-dots-holiday-verify-1129",
             title="Sunday Dots: pre-Monday live verification of Vouch & ScreenHawk",
             area="Distribution", model="gpt-6.1-terra", lane="headless", kind="system", category="analysis", estimate=15,
             not_before="2026-11-29 12:00", prefer_apply_batch=False,
             alt_body=(
                 "Holiday verification task (Nov 29): confirm https://vouch.exampleowner.com/ and https://screenhawk.exampleowner.com/ "
                 "and Chrome Web Store listing load cleanly with working CTAs before Monday traffic. Prefer a clean isolated browser; no posts, no sends."
             )),
        # Gemini (2 tasks = 40 min)
        dict(agent="gemini", work_type="conversion-analysis", slug="holiday-29-gemini-conversion-summary",
             title="Sunday Gemini Conversion: analyze weekend apply/lead conversion & form blockers",
             area="Income", model="gemini", lane="gemini", kind="gemini", category="analysis", estimate=20,
             not_before="2026-11-29 08:00",
             purpose="Review Thu-Sat conversion findings and produce prioritized Monday execution order.",
             outcome="evidence/report.tsv with ranked action items.",
             extra="Analysis only; zero sends."),
        dict(agent="gemini", work_type="verification", slug="holiday-29-gemini-verify-queue",
             title="Sunday Gemini Verification: audit ready/ and completed/ outputs before Monday launch",
             area="System", model="gemini", lane="gemini", kind="gemini", category="analysis", estimate=20,
             not_before="2026-11-29 08:30",
             purpose="Check weekend task evidence for completeness, accuracy, and zero rule violations.",
             outcome="evidence/report.tsv with verified counts.",
             extra="Read-only analysis inside this folder. Use STATUS: SUCCESS when the audit itself finished and evidence/report.tsv is complete, even if the audited packets are incomplete. FAILED is only if the audit did not run or the report is missing."),
    ],
}


def _verify_script_for(item: dict) -> str:
    if item["agent"] in ("instinct", "dots"):
        return (
            "#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
            "test -f RESULT.md\n"
            "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
            "grep -Fxq '## How we verified' RESULT.md\n"
            "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo \"NOT-COMPLETED\"; exit 1; fi\n"
            "echo PASS\n"
        )
    return (
        "#!/bin/bash\nset -euo pipefail\ncd \"$(dirname \"$0\")\"\n"
        "test -f RESULT.md\n"
        "head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'\n"
        "grep -Fxq '## How we verified' RESULT.md\n"
        "if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo \"NOT-COMPLETED\"; exit 1; fi\n"
        "test -s evidence/report.tsv\n"
        "test $(wc -l < evidence/report.tsv) -ge 2\n"
        "python3 - <<'VPY'\nfrom pathlib import Path\n"
        "for p in ('RESULT.md', 'evidence/report.tsv'):\n"
        "    t = Path(p).read_text(errors='ignore')\n"
        "    assert '\\u2014' not in t and '\\u2013' not in t, p + ' contains dash'\n"
        "VPY\necho PASS\n"
    )


def _holiday_scan_roots(queue: Path, home: Path | None = None) -> list[Path]:
    roots = [queue / "ready", queue / "next-queue", queue / "completed"]
    live_q = (Path.home() / "agent-queue").resolve()
    if home is not None:
        roots.append(Path(home))
    elif queue.resolve() == live_q:
        roots.append(Path.home())
    return roots


def _existing_holiday_slugs(queue: Path, home: Path | None = None) -> dict[str, Path]:
    found = {}
    seen = set()
    for p in _holiday_scan_roots(queue, home=home):
        if not p.is_dir():
            continue
        for d in p.iterdir():
            if not d.is_dir() or not (d / "HOLIDAY_DAY").is_file():
                continue
            key = str(d.resolve()) if d.exists() else str(d)
            if key in seen:
                continue
            seen.add(key)
            slug = re.sub(r"^T-\d+[a-z]?-", "", d.name)
            found.setdefault(slug, d)
    return found


def stage_holiday_queue(queue: Path, days=HOLIDAY_DAYS, dry_run: bool = False, alloc_fn=None) -> dict:
    import overnight_topup as ot
    import stage_lint

    queue = Path(queue)
    ready = queue / "ready"
    ready.mkdir(parents=True, exist_ok=True)
    existing = _existing_holiday_slugs(queue)

    staged = []
    skipped_existing = []
    to_stage = []
    for day in days:
        for item in DAY_CATALOG.get(day, []):
            if item["slug"] in existing:
                skipped_existing.append({"day": day, "slug": item["slug"], "folder": existing[item["slug"]].name})
                continue
            to_stage.append((day, item))

    if to_stage and not dry_run:
        if alloc_fn is not None:
            tids = alloc_fn(len(to_stage))
        else:
            from task_ids import allocate_task_ids
            tids = allocate_task_ids(len(to_stage))
    else:
        tids = list(range(99000, 99000 + len(to_stage)))

    for num, (day, item) in zip(tids, to_stage):
        tid = f"T-{num}"
        folder = ready / f"{tid}-{item['slug']}"
        extra = item.get("extra") or item.get("alt_body") or ""
        purpose = item.get("purpose") or f"Execute {item['agent'].title()} holiday {item['work_type']} task for {day}."
        outcome = item.get("outcome") or "Verified handoff sent once via imsg_send.sh (or safely deferred), recorded in handoffs/sent.tsv."
        task_md = (
            f"# {tid}: {item['title']}\n\n"
            f"Purpose: {purpose}\n"
            f"Outcome: {outcome}\n"
            f"Work type: {item['work_type']}\n"
            f"Holiday day: {day} (non-outreach work only; cold outreach resumes Mon Nov 30)\n"
            f"Source: holiday_queue_stager.py ({day})\n"
            f"{extra}\n\n"
            "## Rules\n"
            f"- Board row: {tid}\n"
            "- No cold outreach, no standalone posts, no spending, no everyday Chrome, no PII/address/phone disclosure.\n"
            f"- Never contact or apply to: {EXCL_TEXT}.\n"
            + ("- After opening a PR, run python3 ~/agent-queue/tools/pr_body_check.py on the PR body.\n" if item["kind"] == "pr" else "")
            + "- Finish with RESULT.md starting with STATUS: SUCCESS|BLOCKED|FAILED and section `## How we verified`. No em or en dashes.\n"
        )
        if not dry_run:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "TASK.md").write_text(task_md, encoding="utf-8")
            (folder / "LANE").write_text(item["lane"] + "\n", encoding="utf-8")
            (folder / "MODEL").write_text(item["model"] + "\n", encoding="utf-8")
            (folder / "KIND").write_text(item["kind"] + "\n", encoding="utf-8")
            (folder / "CATEGORY").write_text(item["category"] + "\n", encoding="utf-8")
            (folder / "AREA").write_text(item["area"] + "\n", encoding="utf-8")
            (folder / "VALUE").write_text("A\n" if item["work_type"] in ("qualifying-applications", "product-improvements", "lead-discovery") else "B\n", encoding="utf-8")
            (folder / "ESTIMATE_MIN").write_text(str(item["estimate"]) + "\n", encoding="utf-8")
            (folder / "APPROVED").write_text(
                f"Approved by: holiday_queue_stager\nApproved at: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}\nBoard row: {tid}\n",
                encoding="utf-8",
            )
            (folder / "NOT_BEFORE").write_text(item["not_before"] + "\n", encoding="utf-8")
            (folder / "NB_HARD").write_text(f"holiday-day:{day}\n", encoding="utf-8")
            (folder / "HOLIDAY_DAY").write_text(day + "\n", encoding="utf-8")
            (folder / "WORK_TYPE").write_text(item["work_type"] + "\n", encoding="utf-8")
            (folder / "AGENT_TARGET").write_text(item["agent"] + "\n", encoding="utf-8")
            vpath = folder / "VERIFY.sh"
            vpath.write_text(_verify_script_for(item), encoding="utf-8")
            vpath.chmod(0o755)
            if item["agent"] in ("instinct", "dots"):
                (folder / "HANDOFF_ALT.json").write_text(
                    json.dumps({
                        "agent": item["agent"],
                        "category": item["work_type"],
                        "slug": item["slug"],
                        "prefer_apply_batch": bool(item.get("prefer_apply_batch")),
                        "body": item["alt_body"],
                    }, indent=1) + "\n",
                    encoding="utf-8",
                )
            lint_errs = stage_lint.lint(folder, queue)
            if lint_errs:
                raise RuntimeError(f"stage_lint failed for {folder.name}: {lint_errs}")
        staged.append({"id": tid, "day": day, "agent": item["agent"], "work_type": item["work_type"], "slug": item["slug"], "estimate_min": item["estimate"]})

    return {"staged": staged, "skipped_existing": skipped_existing, "forecast": holiday_forecast(queue)}


def holiday_forecast(queue: Path, days=HOLIDAY_DAYS, home: Path | None = None) -> dict:
    """Summarize staged holiday counts per day, per agent, per work type, and expected hours/outcomes."""
    queue = Path(queue)
    by_day = {d: {"total": 0, "est_min": 0, "by_agent": {}, "by_type": {}} for d in days}
    by_agent = {}
    by_type = {wt: 0 for wt in WORK_TYPES}
    seen = set()

    folders = []
    for p in _holiday_scan_roots(queue, home=home):
        if not p.is_dir():
            continue
        for folder in sorted(p.iterdir()):
            if not folder.is_dir() or not (folder / "HOLIDAY_DAY").is_file():
                continue
            key = str(folder.resolve()) if folder.exists() else str(folder)
            if key in seen:
                continue
            seen.add(key)
            folders.append(folder)
    for folder in folders:
            day = (folder / "HOLIDAY_DAY").read_text(encoding="utf-8").strip()
            if day not in by_day:
                continue
            agent = (folder / "AGENT_TARGET").read_text(encoding="utf-8").strip() if (folder / "AGENT_TARGET").is_file() else "codex"
            wt = (folder / "WORK_TYPE").read_text(encoding="utf-8").strip() if (folder / "WORK_TYPE").is_file() else "research"
            try:
                est = int((folder / "ESTIMATE_MIN").read_text(encoding="utf-8").strip())
            except Exception:
                est = 25
            by_day[day]["total"] += 1
            by_day[day]["est_min"] += est
            by_day[day]["by_agent"][agent] = by_day[day]["by_agent"].get(agent, 0) + 1
            by_day[day]["by_type"][wt] = by_day[day]["by_type"].get(wt, 0) + 1
            by_agent[agent] = by_agent.get(agent, {"count": 0, "est_min": 0})
            by_agent[agent]["count"] += 1
            by_agent[agent]["est_min"] += est
            by_type[wt] = by_type.get(wt, 0) + 1

    # Throughput / pass-rate forecast aligned with readiness_forecast.py
    pass_rates = {"codex": 0.55, "claude": 0.75, "instinct": 0.70, "dots": 0.70, "gemini": 0.65}
    agent_forecast = {}
    total_hours = 0.0
    total_outcomes = 0.0
    for ag, info in sorted(by_agent.items()):
        hrs = round(info["est_min"] / 60.0, 2)
        outcomes = round(info["count"] * pass_rates.get(ag, 0.6), 1)
        total_hours += hrs
        total_outcomes += outcomes
        agent_forecast[ag] = {
            "count": info["count"],
            "scheduled_h": hrs,
            "expected_outcomes": outcomes,
            "supply_decline_refill": ag in ("codex", "claude", "instinct", "dots"),
        }

    return {
        "days": by_day,
        "by_agent": agent_forecast,
        "by_work_type": by_type,
        "total_tasks": sum(d["total"] for d in by_day.values()),
        "total_scheduled_h": round(total_hours, 2),
        "expected_outcomes": round(total_outcomes, 1),
        "outreach_sends_scheduled": 0,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--stage", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--forecast", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    if args.stage:
        res = stage_holiday_queue(q, dry_run=args.dry_run)
        print(json.dumps(res, indent=1))
        return 0
    print(json.dumps(holiday_forecast(q), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
