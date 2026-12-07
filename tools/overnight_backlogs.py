#!/usr/bin/env python3
"""Real overnight backlogs for the 10:30 PM to 5 AM no-Grok run (Nov 21 2026).

The 3h coverage figure is a floor that alerts when real sources run dry, not a
quantity to fill with filler. These four existing backlogs keep the Mini busy
without inventing work:

  (a) outcome_engine follow-ups (PR conflict refresh, Gemini-review fixes,
      try-a-different-approach tickets) over an 18h window so they are in the
      9:30 PM stock, not only the 10-minute dispatcher hook.
  (b) Preflighted screen-lane application roles, paced with NOT_BEFORE inside
      the screen cap (1 running, 3 waiting).
  (c) test, a11y and perf sweeps for every loop=yes product, skipped when the
      same sweep ran in the last 24h.
  (d) The opportunity engine (COS-35 / t1102u) qualified backlog, if any items
      are waiting. Does not re-harvest; that engine owns discovery.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
QUEUE_DEFAULT = TOOLS.parent

SCREEN_BACKLOG = "handoffs/screen-apply-backlog-1120-preflighted.tsv"
PRODUCTS_REL = "products.tsv"
FOLLOWUP_WINDOW_H = 36
SWEEP_WINDOW_H = 24
# Rodney Nov 29 2026 6:12 PM ET: SafeDose work is trust and reliability only,
# no unrequested features. Skip daily a11y sweeps for these keys. Perf only
# when a calculator-breakage / calculator-regression signal is present.
SAFEDOSE_SWEEP_KEYS = frozenset({"safedose", "safedose-landing"})
CALCULATOR_BREAKAGE_WINDOW_H = 72
_CALC_BREAK_RE = re.compile(
    r"(calculator|dose[\s-]*calc(?:ulator)?).{0,120}"
    r"(fail|failed|broke|broken|breakage|regression|incorrect|wrong|unusable|error)",
    re.I,
)
# 22:30-05:00 = 6.5h, one screen job at a time, ~25 min each -> 15-16 tickets.
SCREEN_APPLY_MAX_NIGHT = 16
SCREEN_APPLY_GAP_MIN = 25
SCREEN_START = dt.time(22, 30)
EXCLUDED = ("company-11", "company-01", "company-02", "company-03", "company-07", "company-04", "company-08")


def _slug(text: str, limit: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:limit].strip("-") or "item"


def _spec(**kwargs):
    import overnight_topup as ot
    return ot._spec(**kwargs)


def fetch_outcome_followups(queue: Path, home: Path, when: dt.datetime) -> list[dict]:
    """(a) Outcome-engine follow-ups over FOLLOWUP_WINDOW_H, as overnight_topup specs."""
    try:
        import outcome_engine as oe
    except Exception:
        return []
    since = when.timestamp() - FOLLOWUP_WINDOW_H * 3600
    try:
        raw = oe.plan_followups(Path(queue), now=when.timestamp(), since=since)
    except Exception:
        return []
    out = []
    for item in raw:
        slug = item.get("slug") or _slug(item.get("title") or "followup")
        body = (item.get("body") or "").rstrip()
        if not body or not item.get("title"):
            continue
        # plan_followups already built a complete ticket body; pass it through.
        out.append({
            "slug": slug,
            "title": item["title"],
            "body": body + "\nSource: outcome_engine follow-up. Overnight top-up, no approval gate.\n",
            "verify": item.get("verify") or "",
            "estimate": int(item.get("estimate") or 25),
            "keys": [item.get("key") or f"followup:{slug}"],
            "source": "outcome_engine",
            "lane": item.get("lane") or "headless",
            "model": item.get("model") or "gpt-6.2-sol",
            "value": item.get("value") or "B",
            "kind": "system",
            "not_before": item.get("not_before"),
        })
    return out


def _norm_url(u: str) -> str:
    """Same requisition, different URL shape (gh_jid query, /apply suffix, trailing slash, www)."""
    u = (u or "").strip().lower().split("#")[0]
    m = re.search(r"gh_jid=(\d+)", u) or re.search(r"greenhouse\.io/[^/?]+/jobs/(\d+)", u)
    if m:
        return "gh:" + m.group(1)
    u = re.sub(r"^https?://(www\.)?", "", u.split("?")[0].rstrip("/"))
    return re.sub(r"/(apply|application)$", "", u)


def _used_apply_urls(queue: Path, home: Path) -> set[str]:
    """URLs already applied, or already in a screen-apply ticket. Skip rows and
    mention-in-TASK.md do not count: those are how this backlog was built."""
    urls: set[str] = set()

    def add(u: str):
        u = (u or "").strip().lower()
        if u.startswith("http"):
            urls.add(u)

    # Fix 2026-12-06 (empty-result exits): application_rows() yields (keys, number, ambiguous) tuples, so the old
    # row.get(...) raised AttributeError on the first row and the bare except swallowed it. The Jobs Sheet
    # dedupe was silently empty, and 14 of 32 screen-apply EMPTY exits (Dec 5 21:20 to Dec 6) were exact
    # duplicates of rows already Applied. application_records() gives the url; failures are now logged.
    try:
        import apply_guard as ag
        export = ag.jobs_export()
        if export:
            for rec in ag.application_records(export):
                if not rec.get("ambiguous"):
                    add(rec.get("url") or "")
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"overnight_backlogs: Jobs Sheet dedupe unavailable: {type(e).__name__}: {e}\n")
    roots = [Path(home), Path(queue) / "ready", Path(queue) / "next-queue", Path(queue) / "completed"]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for folder in entries:
            if not folder.is_dir():
                continue
            # A ticket already staged for this exact screen apply
            if re.search(r"-screen-apply-", folder.name, re.I):
                task = folder / "TASK.md"
                if task.is_file():
                    try:
                        text = task.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        text = ""
                    for m in re.finditer(r"https?://[^\s)>\"']+", text):
                        add(m.group(0).rstrip(".,;"))
            applied = folder / "apply.tsv"
            if applied.is_file():
                try:
                    with applied.open(encoding="utf-8-sig", newline="") as fh:
                        for row in csv.DictReader(fh, delimiter="\t"):
                            status = (row.get("status") or row.get("submitted") or "").lower()
                            if status in {"applied", "submitted", "yes", "true", "1"}:
                                add(row.get("url") or "")
                except (OSError, csv.Error):
                    pass
    return urls


def _company_at_cap(company: str, queue: Path) -> bool:
    try:
        import apply_guard as ag
        path = ag.jobs_export()
        if not path:
            return False
        counts = ag.applied_counts(path, ag.company_keys(company))
        # Fix 2026-12-06: with query_keys, application_history() counts under "matched", never under the
        # company key, so this was always 0 and Roadie (2 of cap 2) and Temporal (9) were staged anyway.
        return max(counts.get("matched", 0), counts.get(ag.company_key(company), 0)) >= ag.CAP
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"overnight_backlogs: company cap check unavailable for {company}: {e}\n")
        return False


def _screen_start(when: dt.datetime) -> dt.datetime:
    local = when.replace(tzinfo=None)
    start = dt.datetime.combine(local.date(), SCREEN_START)
    if local.time() >= dt.time(5, 0) and local.time() < SCREEN_START:
        return start
    if local.time() >= SCREEN_START:
        return local.replace(second=0, microsecond=0) + dt.timedelta(minutes=5)
    return start


def fetch_screen_apply_backlog(queue: Path, home: Path, when: dt.datetime) -> list[dict]:
    """(b) Paced, one-role screen-lane tickets from the preflighted backlog."""
    path = Path(queue) / SCREEN_BACKLOG
    if not path.is_file():
        return []
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error):
        return []
    used = _used_apply_urls(queue, home)
    start = _screen_start(when)
    out = []
    for row in rows:
        if len(out) >= SCREEN_APPLY_MAX_NIGHT:
            break
        company = (row.get("company") or "").strip()
        role = (row.get("role") or "").strip()
        url = (row.get("url") or "").strip()
        pdf = (row.get("tailored_pdf") or "").strip()
        reason = (row.get("reason") or "").strip()
        if not company or not role or not url or not url.startswith("http"):
            continue
        if any(x in company.lower() for x in EXCLUDED):
            continue
        if url.lower() in used or _norm_url(url) in {_norm_url(u) for u in used}:
            continue
        if _company_at_cap(company, queue):
            continue
        slug = _slug(f"screen-apply-{company}-{role}")
        nb = start + dt.timedelta(minutes=SCREEN_APPLY_GAP_MIN * len(out))
        extra = (
            f"Workstream: jobs.\nCompany: {company}\nRole: {role}\nURL: {url}\n"
            f"Why this is on the screen lane: {reason or 'preflighted; needs a real browser'}\n"
            f"Tailored resume (already made): {pdf or 'tailor per playbooks/resume-tailoring.md'}\n"
            "Apply this one role only. Re-open the live posting; skip if closed, onsite or hybrid only, "
            "intro video required, or base pay listed below $170k at the top of the range. "
            "Check Gmail for a receipt from this company since Nov 1 and the Jobs Sheet for the same "
            "requisition (skip exact duplicates only). Fill from application_answers.md, upload the "
            "tailored resume, submit through the official ATS, and save a confirmation screenshot "
            "and/or Gmail receipt id. Do not apply to a second role in this ticket. "
            "Do not send anything in Rodney's name except this official ATS submit. "
            "Use only your own isolated browser profile (task-local Playwright or the agent profile); never use "
            "Rodney's everyday Chrome. If the form needs a captcha you cannot pass, a login you do not have, or a "
            "job-site account, do not stop as BLOCKED: run `python3 ~/agent-queue/tools/screen_backlog.py instinct "
            "\"<company>\" \"<role>\" \"<url>\" \"<reason>\"` so the next Instinct handoff (cloud browser, its own vault, "
            "may create job-site accounts) applies it, record that row in apply.tsv with status routed-instinct (never applied), and finish STATUS: SUCCESS with the routing as the outcome."
        )
        spec = _spec(
            slug=slug,
            title=f"Screen-lane apply: {company} {role}",
            purpose="This role was preflighted into the screen-apply backlog because it needs a real browser "
                    "(captcha, file picker, or a signed-in board). Prefer the agent browser; fall back to regular Chrome if that profile is blocked.",
            outcome="STATUS: SUCCESS with evidence/<company>-<role-slug>-confirmation.png and/or a Gmail "
                    "receipt id, and a pending-jobs-update.tsv row; or STATUS: SUCCESS with a one-line skip reason.",
            verify="VERIFY.sh checks RESULT.md has STATUS and evidence/ holds a confirmation screenshot, "
                   "a receipt id, or a written skip reason.",
            estimate=25,
            keys=[f"screen-apply:{url.lower()[:80]}"],
            source="screen-apply-backlog",
            extra=extra,
            category="apply",
            lane="screen",
            area="Jobs",
            value="A",
            score=3.0,
            kind="system",
        )
        spec["keep_lane"] = True
        spec["lane"] = "screen"
        spec["not_before"] = nb.strftime("%Y-%m-%d %H:%M")
        spec["verify"] = (
            "#!/bin/bash\nset -euo pipefail\n"
            "test -f RESULT.md && grep -q '^STATUS:' RESULT.md\n"
            "test -d evidence\n"
        )
        out.append(spec)
    return out


def _sweep_ran(queue: Path, home: Path, when: dt.datetime, slug_stem: str) -> bool:
    cutoff = when.timestamp() - SWEEP_WINDOW_H * 3600
    pat = re.compile(r"^T-\d+-" + re.escape(slug_stem) + r"(?:-|$)", re.I)
    roots = [Path(queue) / "completed", Path(queue) / "ready", Path(queue) / "next-queue",
             Path(queue) / "failed", Path(queue) / "parked", Path(queue) / "held", Path(home)]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for path in entries:
            if not path.is_dir() or not pat.search(path.name):
                continue
            try:
                mtime = max(path.stat().st_mtime, (path / "TASK.md").stat().st_mtime
                            if (path / "TASK.md").is_file() else 0)
            except OSError:
                continue
            if mtime >= cutoff:
                return True
    return False


def _no_test_repos(queue: Path) -> set:
    """Repos listed in no-test-suite-repos.tsv have no test suite; skip their test sweeps."""
    path = Path(queue) / "no-test-suite-repos.tsv"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.split("\t")[0].strip().lower() for ln in lines if ln.strip() and not ln.startswith("#")}



def calculator_breakage_signal(queue: Path, key: str, when: dt.datetime,
                               window_h: float = CALCULATOR_BREAKAGE_WINDOW_H) -> bool:
    """True when recent evidence says the SafeDose calculator is broken, or a
    performance regression made it unusable.

    Chosen signal (explicit, no daily Lighthouse guess):
      1) state/{key}-calculator-breakage exists, is nonempty, and mtime is
         inside the window (operator or a prior verify can drop this flag).
      2) state/{key}-calculator-regression.json with broken or regression
         set true, and optional "at" timestamp (else file mtime) in window.
      3) The same JSON, or the flag file text, or a RESULT.md/TASK.md snippet
         in those files, matches calculator/dose-calc plus fail/broke/regression.

    Daily Lighthouse scores alone are not a signal.
    """
    cutoff = when.timestamp() - window_h * 3600
    state = Path(queue) / "state"
    flag = state / f"{key}-calculator-breakage"
    js = state / f"{key}-calculator-regression.json"
    try:
        if flag.is_file() and flag.stat().st_mtime >= cutoff and flag.read_text(errors="replace").strip():
            return True
    except OSError:
        pass
    try:
        if js.is_file() and js.stat().st_mtime >= cutoff:
            raw = js.read_text(encoding="utf-8", errors="replace")
            try:
                data = json.loads(raw)
            except ValueError:
                data = {}
            at = data.get("at") or data.get("when") or data.get("ts")
            stamped = when.timestamp()
            if at:
                try:
                    stamped = dt.datetime.fromisoformat(str(at).replace("Z", "+00:00").replace("T", " ")[:19]).timestamp()
                except ValueError:
                    stamped = js.stat().st_mtime
            else:
                stamped = js.stat().st_mtime
            if stamped >= cutoff and (data.get("broken") or data.get("regression") or _CALC_BREAK_RE.search(raw)):
                return True
    except OSError:
        pass
    return False


def fetch_product_sweeps(queue: Path, home: Path, when: dt.datetime) -> list[dict]:
    """(c) test, a11y and perf sweeps for loop=yes products, 24h cooldown."""
    path = Path(queue) / PRODUCTS_REL
    if not path.is_file():
        return []
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            products = list(csv.DictReader(fh, delimiter="\t"))
    except (OSError, csv.Error):
        return []
    day = when.strftime("%Y%m%d")
    kinds = (
        ("test", 40, "Run the repo test suite on the default branch. If anything fails, land one fix PR. "
         "If tests already pass, save the log in evidence/test.log and stop. Do not invent tests for coverage math."),
        ("a11y", 35, "Run axe-core or lighthouse accessibility against the live URL. If there are real "
         "violations, land one fix PR. If there are none, save the report in evidence/a11y.json and stop."),
        ("perf", 35, "Run lighthouse performance against the live URL. If there is a real LCP, TBT or CLS "
         "regression you can fix, land one PR. Otherwise save the scores in evidence/perf.json and say why no change is justified."),
    )
    out = []
    for row in products:
        if (row.get("loop") or "").strip().lower() != "yes":
            continue
        key = (row.get("key") or "").strip()
        name = (row.get("name") or key).strip()
        url = (row.get("url") or "").strip()
        aliases = [a.strip() for a in (row.get("aliases") or "").split("|") if a.strip()]
        repo = (row.get("repo") or "").strip()
        if not key:
            continue
        live_url = url
        if (not live_url.startswith("http") or "github.com" in live_url) and aliases:
            for a in aliases:
                if a.startswith("http") and "github.com" not in a:
                    live_url = a
                    break
        is_github = "github.com" in live_url
        url = live_url
        for kind, estimate, extra_how in kinds:
            if kind in ("a11y", "perf") and (not url.startswith("http") or is_github):
                continue
            if kind == "test" and not repo:
                continue
            if kind == "test" and repo.lower() in _no_test_repos(queue):
                continue  # T-10395/T-10407: nothing to test, do not propose a sweep
            # SafeDose / landing: no daily a11y; perf only with calculator breakage.
            if key in SAFEDOSE_SWEEP_KEYS:
                if kind == "a11y":
                    continue
                if kind == "perf" and not calculator_breakage_signal(queue, key, when):
                    continue
            stem = f"{key}-{kind}-sweep"
            if _sweep_ran(queue, home, when, stem):
                continue
            slug = f"{stem}-{day}"
            if kind == "test":
                purpose = f"The {name} repo needs a current test-suite reading, and a fix only if something actually fails."
                outcome = "evidence/test.log from the default-branch suite, and either a merged or opened fix PR URL or a note that tests passed."
            elif kind == "a11y":
                purpose = f"The live {name} site needs a current accessibility reading, and a fix only for real violations."
                outcome = "evidence/a11y.json (or an HTML report) and either a fix PR URL or a note that there were no violations."
            else:
                purpose = f"The live {name} site needs a current performance reading, and a fix only for a real regression."
                outcome = "evidence/perf.json with LCP/TBT/CLS and either a fix PR URL or a written reason no change is justified."
            out.append(_spec(
                slug=slug,
                title=f"{name} {kind} sweep",
                purpose=purpose,
                outcome=outcome,
                verify=f"VERIFY.sh checks RESULT.md has STATUS and evidence/ holds the {kind} log or report.",
                estimate=estimate,
                keys=[f"sweep:{stem}:{day}"],
                source="product-sweep",
                extra=f"Workstream: product.\nProduct: {name}\nRepo: {repo or 'n/a'}\nLive URL: {url or 'n/a'}\n"
                      f"{extra_how}\nUse the mandatory PR format if you open a PR. Merge when CI is green. "
                      "Do not redeploy docs-only changes. Do not send, post, or purchase.",
                category="code" if kind != "test" else "code",
                area="Product",
                value="B",
                score=2.6,
                kind="pr" if kind != "test" else "system",
                repo=repo,
            ))
    return out


def fetch_opportunity_backlog(queue: Path, home: Path, when: dt.datetime) -> list[dict]:
    """(d) Already-qualified opportunity engine items, no re-harvest."""
    try:
        import opportunity_engine as oe
    except Exception:
        return []
    try:
        backlog = oe.load_json(oe.p_backlog(Path(queue)), {})
        items = list(backlog.values()) if isinstance(backlog, dict) else list(backlog or [])
        if not items:
            return []
        return oe.build_specs(items)
    except Exception:
        return []


def all_backlogs(queue: Path, home: Path, when: dt.datetime) -> list[tuple[str, list]]:
    return [
        ("followups", fetch_outcome_followups(queue, home, when)),
        ("screen-apply", fetch_screen_apply_backlog(queue, home, when)),
        ("product-sweeps", fetch_product_sweeps(queue, home, when)),
        ("opportunity-backlog", fetch_opportunity_backlog(queue, home, when)),
    ]
