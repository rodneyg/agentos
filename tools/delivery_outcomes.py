#!/usr/bin/env python3
"""Four-state delivery accounting: PR opened, PR merged, deploy READY, live feature.

Each later state requires evidence. A SUCCESS result, a GitHub PR URL, the word
"merged", a preview Vercel check, or a claim that "Vercel deployment succeeded"
is not enough to record merged, deployed, or live.

Callers (VERIFY helpers, batch_report, morning proof, distribution_log) should
record and display the four states separately. This module does not call the
network; inject evidence from gh, Vercel, or curl.
"""
from __future__ import annotations

import re
from typing import Any

PR_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)/pull/(\d+)",
    re.I,
)
SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b", re.I)
# Official production hosts, not per-deploy preview aliases.
PREVIEW_HOST_RE = re.compile(r"(^|\.)vercel\.app$", re.I)
PREVIEW_ALIAS_RE = re.compile(r"-rodneygs-projects\.vercel\.app$", re.I)
GITHUB_HOST_RE = re.compile(r"(^|\.)github\.com$", re.I)

DEFAULT_BRANCHES = frozenset({"main", "master"})
PROD_ENVS = frozenset({"production", "prod"})
READY_STATES = frozenset({"ready", "success", "succeeded"})

BLOCK_RE = re.compile(
    r"^PR opened:\s*(?P<opened>yes|no)\s*(?P<opened_url>\S+)?\s*$"
    r"|^PR merged:\s*(?P<merged>yes|no)\s*(?P<merged_rest>.*)$"
    r"|^Deployment:\s*(?P<deploy>\S+)\s*(?P<deploy_rest>.*)$"
    r"|^Live feature:\s*(?P<live>yes|no)\s*(?P<live_rest>.*)$",
    re.I | re.M,
)

# Bare "merged" used to match evidence/merged.json and "inventory of merged pull
# requests", so no-change changelog tickets failed VERIFY as SUCCESS-WITHOUT-EVIDENCE
# (T-...79545013, 0.077s). Require claim-like wording. squash-merged still counts.
CLAIM_MERGED_RE = re.compile(
    r"\b("
    r"squash[ -]?merged"
    r"|pr merged"
    r"|was merged"
    r"|were merged"
    r"|got merged"
    r"|successfully merged"
    r"|merge commit"
    r"|merged (?:it|the|this|into|to|onto|in)\b"
    r"|merged https://"
    r")",
    re.I,
)
CLAIM_DEPLOY_RE = re.compile(
    r"(?<![Ff]orward[ -])\b("
    r"deployed(?! engineer)(?![-_][Ee]ngineer)"
    r"|deployment succeeded|deployment completed"
    r"|vercel(?: production)?(?: deployment)?(?: succeeded| completed| ready)"
    r"|production(?: deployment)?(?: succeeded| ready)"
    r")\b",
    re.I,
)
CLAIM_LIVE_RE = re.compile(
    r"\b(live (?:at|on|url|feature|in prod\w*|now)|(?<!not )(?<!n't )(?:is|are|now) live|working (?:in|on) production|verified live|production url)\b",
    re.I,
)


def parse_pr_urls(text: str) -> list[dict[str, Any]]:
    found = []
    seen = set()
    for m in PR_URL_RE.finditer(text or ""):
        url = m.group(0)
        if url in seen:
            continue
        seen.add(url)
        found.append(
            {
                "owner": m.group(1),
                "repo": m.group(2),
                "number": int(m.group(3)),
                "url": url,
            }
        )
    return found


def _host(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url or "", re.I)
    return (m.group(1) if m else "").lower()


def is_production_url(url: str) -> bool:
    """True for a public product URL. GitHub PR links and preview aliases are not."""
    if not (url or "").startswith("http"):
        return False
    host = _host(url)
    if not host or GITHUB_HOST_RE.search(host):
        return False
    if PREVIEW_ALIAS_RE.search(host):
        return False
    return True


def is_preview_url(url: str) -> bool:
    host = _host(url)
    return bool(PREVIEW_ALIAS_RE.search(host))


def empty_states() -> dict[str, Any]:
    return {
        "pr_opened": False,
        "pr_url": "",
        "pr_merged": False,
        "merge_sha": "",
        "merge_base": "",
        "deploy_ready": False,
        "deploy_env": "",
        "deploy_sha": "",
        "deploy_state": "",
        "live_works": False,
        "live_url": "",
        "live_http": "",
        "notes": [],
        "overclaims": [],
    }


def _parse_structured_block(text: str) -> dict[str, Any]:
    """Read an evidence block previously written by format_result_block."""
    states = empty_states()
    if not text:
        return states
    for raw in text.splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith("pr opened:"):
            rest = line.split(":", 1)[1].strip()
            states["pr_opened"] = rest.lower().startswith("yes")
            urls = parse_pr_urls(rest)
            if urls:
                states["pr_url"] = urls[0]["url"]
        elif low.startswith("pr merged:"):
            rest = line.split(":", 1)[1].strip()
            states["pr_merged"] = rest.lower().startswith("yes")
            sha = SHA_RE.search(rest)
            if sha:
                states["merge_sha"] = sha.group(0)
            base = re.search(r"\bon\s+(main|master)\b", rest, re.I)
            if base:
                states["merge_base"] = base.group(1).lower()
        elif low.startswith("deployment:"):
            rest = line.split(":", 1)[1].strip()
            token = rest.split()[0] if rest else ""
            states["deploy_state"] = token
            states["deploy_ready"] = token.lower() in READY_STATES
            env = re.search(r"\benv=(\S+)", rest, re.I)
            if env:
                states["deploy_env"] = env.group(1)
            sha = re.search(r"\bsha=([0-9a-f]{7,40})", rest, re.I)
            if sha:
                states["deploy_sha"] = sha.group(1)
        elif low.startswith("live feature:"):
            rest = line.split(":", 1)[1].strip()
            states["live_works"] = rest.lower().startswith("yes")
            murl = re.search(r"https?://\S+", rest)
            if murl:
                states["live_url"] = murl.group(0).rstrip(".,)")
            http = re.search(r"\bHTTP\s+(\d{3})\b", rest, re.I)
            if http:
                states["live_http"] = http.group(1)
    return states


def classify(text: str = "", evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return four states. Claims in prose are not evidence.

    evidence may include:
      pr: {url, state, merged, merge_sha, base, default_branch}
      deploy: {environment, state, sha, contains_commit}
      live: {url, http_status, body_ok}
    """
    text = text or ""
    ev = evidence or {}
    states = empty_states()
    structured = _parse_structured_block(text)
    prs = parse_pr_urls(text)
    if ev.get("pr", {}).get("url"):
        states["pr_url"] = ev["pr"]["url"]
        states["pr_opened"] = True
    elif structured["pr_url"]:
        states["pr_url"] = structured["pr_url"]
        states["pr_opened"] = True
    elif prs:
        states["pr_url"] = prs[0]["url"]
        states["pr_opened"] = True

    pr = ev.get("pr") or {}
    if pr:
        default = (pr.get("default_branch") or "main").lower()
        base = (pr.get("base") or pr.get("baseRefName") or "").lower()
        merged = bool(pr.get("merged") or pr.get("mergedAt") or str(pr.get("state", "")).lower() == "merged")
        sha = pr.get("merge_sha") or pr.get("mergeCommit") or ""
        if isinstance(sha, dict):
            sha = sha.get("oid") or ""
        on_default = base in DEFAULT_BRANCHES or (base and base == default)
        if merged and sha and on_default:
            states["pr_merged"] = True
            states["merge_sha"] = sha
            states["merge_base"] = base or default
        elif merged and sha and not on_default:
            states["pr_merged"] = False
            states["merge_sha"] = sha
            states["merge_base"] = base
            states["notes"].append(
                f"merged to {base or 'non-default branch'}, not the default branch"
            )
        elif merged and not sha:
            states["notes"].append("merge claimed but no merge commit sha provided")
    elif structured["pr_merged"] and structured["merge_sha"] and structured["merge_base"] in DEFAULT_BRANCHES:
        # A previously recorded evidence block counts; bare prose does not.
        states["pr_merged"] = True
        states["merge_sha"] = structured["merge_sha"]
        states["merge_base"] = structured["merge_base"]

    dep = ev.get("deploy") or {}
    if dep:
        env = str(dep.get("environment") or dep.get("env") or "").lower()
        st = str(dep.get("state") or dep.get("readyState") or "").lower()
        sha = dep.get("sha") or ""
        contains = bool(dep.get("contains_commit"))
        merge_sha = states["merge_sha"] or (pr.get("merge_sha") if pr else "")
        sha_matches = bool(sha and merge_sha and (sha.startswith(str(merge_sha)[:7]) or str(merge_sha).startswith(str(sha)[:7])))
        if env in PROD_ENVS and st in READY_STATES and (sha_matches or contains):
            states["deploy_ready"] = True
            states["deploy_env"] = env
            states["deploy_sha"] = sha
            states["deploy_state"] = st
        else:
            why = []
            if env not in PROD_ENVS:
                why.append(f"env={env or 'missing'} is not production")
            if st not in READY_STATES:
                why.append(f"state={st or 'missing'} is not READY")
            if not (sha_matches or contains):
                why.append("commit not shown to be in the production deployment")
            states["notes"].append("deploy evidence rejected: " + "; ".join(why))
    elif structured["deploy_ready"] and str(structured["deploy_env"]).lower() in PROD_ENVS:
        states["deploy_ready"] = True
        states["deploy_env"] = structured["deploy_env"]
        states["deploy_sha"] = structured["deploy_sha"]
        states["deploy_state"] = structured["deploy_state"]

    live = ev.get("live") or {}
    if live:
        url = live.get("url") or ""
        http = live.get("http_status")
        body_ok = live.get("body_ok", True)
        try:
            code = int(http) if http is not None and str(http) != "" else 0
        except (TypeError, ValueError):
            code = 0
        if is_production_url(url) and 200 <= code < 400 and body_ok:
            states["live_works"] = True
            states["live_url"] = url
            states["live_http"] = str(code)
        else:
            why = []
            if not is_production_url(url):
                why.append("url is not a production product URL")
            if not (200 <= code < 400):
                why.append(f"http={http or 'missing'}")
            if not body_ok:
                why.append("body check failed")
            states["notes"].append("live evidence rejected: " + "; ".join(why))
    elif structured["live_works"] and is_production_url(structured["live_url"]) and str(structured["live_http"]).startswith("2"):
        states["live_works"] = True
        states["live_url"] = structured["live_url"]
        states["live_http"] = structured["live_http"]

    # Later states may not be set without earlier evidence.
    if states["live_works"] and not states["deploy_ready"]:
        # A working production URL of an older release is not proof this commit shipped.
        if states["pr_merged"]:
            states["live_works"] = False
            states["notes"].append(
                "live URL responded but there is no production READY evidence for this merge commit"
            )
    if states["deploy_ready"] and not states["pr_merged"]:
        states["deploy_ready"] = False
        states["notes"].append("deployment cannot be recorded before a default-branch merge")

    states["overclaims"] = overclaims(text, states)
    return states


def overclaims(text: str, states: dict[str, Any] | None = None) -> list[str]:
    """Claims in the text that go past what evidence in states supports."""
    states = states or classify(text)
    flags = []
    if CLAIM_MERGED_RE.search(text or "") and not states.get("pr_merged"):
        flags.append("claimed merged without a merge commit on the default branch")
    if CLAIM_DEPLOY_RE.search(text or "") and not states.get("deploy_ready"):
        flags.append("claimed deployment without production READY evidence for the merge commit")
    if CLAIM_LIVE_RE.search(text or "") and not states.get("live_works"):
        flags.append("claimed live without a production URL check")
    # A GitHub PR URL stored as a "live" URL is an overclaim of live.
    if re.search(r"\bstatus\s*=\s*live\b", text or "", re.I):
        url = states.get("pr_url") or ""
        if url and not states.get("live_works"):
            flags.append("status=live used for a GitHub PR without live evidence")
    return flags


def format_result_block(states: dict[str, Any]) -> str:
    opened = "yes" if states.get("pr_opened") else "no"
    url = states.get("pr_url") or ""
    opened_line = f"PR opened: {opened}" + (f" {url}" if url else "")
    if states.get("pr_merged"):
        merged_line = (
            f"PR merged: yes {states.get('merge_sha')} on {states.get('merge_base') or 'main'}"
        )
    else:
        merged_line = "PR merged: no"
        if states.get("merge_base") and states.get("merge_base") not in DEFAULT_BRANCHES:
            merged_line += f" (merged off default onto {states['merge_base']})"
    if states.get("deploy_ready"):
        deploy_line = (
            f"Deployment: READY env={states.get('deploy_env') or 'production'} "
            f"sha={states.get('deploy_sha')}"
        )
    else:
        deploy_line = "Deployment: no"
    if states.get("live_works"):
        live_line = f"Live feature: yes {states.get('live_url')} HTTP {states.get('live_http')} (reachability only, not functional proof)"
    else:
        live_line = "Live feature: no"
    notes = states.get("notes") or []
    over = states.get("overclaims") or []
    extra = []
    if notes:
        extra.append("Delivery notes: " + "; ".join(notes))
    if over:
        extra.append("Overstated: " + "; ".join(over))
    return "\n".join([opened_line, merged_line, deploy_line, live_line] + extra)


def format_morning_section(delivery: dict[str, Any]) -> list[str]:
    """Lines for the morning proof Delivery outcomes section."""
    lines = ["", "Delivery outcomes"]
    if not delivery:
        lines.append("- no four-state evidence recorded")
        return lines
    counts = delivery.get("counts") or {}
    lines.append(
        f"- PRs reported: {delivery.get('reported', counts.get('reported', 0))}"
    )
    lines.append(f"- PR opened (with URL): {counts.get('opened', delivery.get('opened', 0))}")
    lines.append(
        f"- PR merged onto default branch: {counts.get('merged', delivery.get('merged', 0))}"
    )
    lines.append(
        f"- Production deployment READY for that commit: {counts.get('deployed', delivery.get('deployed', 0))}"
    )
    lines.append(
        f"- Production reachable, HTTP only (not proof a feature works): {counts.get('live', delivery.get('live', 0))}"
    )
    five = delivery.get("five")
    if five:
        st = five.get("states") or {}
        names = {"opened": "1 Opened or created", "merged": "2 Merged or accepted", "deployed": "3 Deployed or published",
                 "functional": "4 Functionally verified (type-matched)", "result": "5 Measurable user or economic result"}
        for k in STATE_KEYS:
            c = st.get(k) or {}
            lines.append(f"- {names[k]}: {c.get('verified', 0)} verified, {c.get('unverified', 0)} unverified, {c.get('n/a', 0)} n/a")
        if five.get("categories"):
            lines.append("- Work categories: " + ", ".join(f"{k}={v}" for k, v in sorted(five["categories"].items())))
    if delivery.get("unevidenced"):
        lines.append(f"- PR tasks with no verifier evidence collected yet: {delivery['unevidenced']} (states unknown, not counted as verified)")
    over = delivery.get("overstated") or delivery.get("overclaims") or []
    if over:
        lines.append(f"- Overstated claims: {len(over)}")
        for item in over[:20]:
            if isinstance(item, dict):
                lines.append(f"  - {item.get('pr') or item.get('key')}: {item.get('reason')}")
            else:
                lines.append(f"  - {item}")
    else:
        lines.append("- Overstated claims: 0")
    if delivery.get("sheet"):
        lines.append(f"- Table: {delivery['sheet']}")
    return lines


def distribution_status_from_result(
    result_text: str,
    url: str = "",
    verified_text: str = "",
    evidence: dict[str, Any] | None = None,
) -> str:
    """Map a finished ticket to a distribution-log status without overclaiming live.

    A GitHub PR URL is never 'live' unless live_works evidence is present.
    A successful public listing URL (not a PR, not a preview alias) may be live.
    """
    text = "\n".join([result_text or "", verified_text or "", url or ""])
    status_line = ""
    for line in (result_text or "").splitlines():
        if line.upper().startswith("STATUS:"):
            status_line = line.split(":", 1)[1].strip().upper()
            break
    if status_line == "BLOCKED" or (verified_text or "").upper().startswith("VERDICT: FAIL"):
        return "blocked"
    if status_line == "FAILED":
        return "rejected"
    states = classify(text, evidence)
    if states["live_works"]:
        return "live"
    target = url or (states.get("pr_url") or "")
    if parse_pr_urls(target) or parse_pr_urls(result_text or ""):
        return "queued"
    if is_preview_url(target):
        return "queued"
    # A public listing is live only when the independent verifier passed it (VERIFIED.md
    # VERDICT: PASS) or listing evidence was collected. The executor's SUCCESS is not enough.
    passed = (verified_text or "").lstrip().upper().startswith("VERDICT: PASS")
    listing = ((evidence or {}).get("published") or {})
    if status_line == "SUCCESS" and is_production_url(target) and (passed or (listing.get("url") and listing.get("content_ok"))):
        return "live"
    return "queued"


def success_claim_failures(result_text: str, evidence: dict[str, Any] | None = None) -> list[str]:
    """VERIFY helper: FAIL-closed if SUCCESS text claims a later state without evidence."""
    if not (result_text or "").lstrip().upper().startswith("STATUS: SUCCESS"):
        return []
    fs = five_states(result_text, evidence, (evidence or {}).get("files"), (evidence or {}).get("task_md", ""))
    return [f"SUCCESS-WITHOUT-EVIDENCE {item}" for item in fs["overclaims"]]


def batch_fields(result_text: str, evidence: dict[str, Any] | None = None) -> dict[str, str]:
    """Columns for batch_report: each state is yes only with evidence."""
    states = classify(result_text or "", evidence)
    return {
        "pr_opened": (states["pr_url"] if states["pr_opened"] else "no"),
        "pr_merged": (
            f"{states['merge_sha']} on {states['merge_base']}" if states["pr_merged"] else "no"
        ),
        "deploy_ready": (
            f"READY env={states['deploy_env']} sha={states['deploy_sha']}"
            if states["deploy_ready"]
            else "no"
        ),
        "live_works": (
            f"{states['live_url']} HTTP {states['live_http']}" if states["live_works"] else "no"
        ),
        "overstated": "; ".join(states["overclaims"]) or "no",
    }


# ---------------------------------------------------------------------------
# Five states, type-matched functional verification (Nov 21 2026, Rodney t1101u).
#
#   1 opened/created   2 merged/accepted   3 deployed/published
#   4 functionally verified   5 measurable user or economic result
#
# Each state is "verified" (with evidence and a link), "unverified" (missing or
# rejected evidence, the conservative default), or "n/a" (does not apply to this
# kind of work). A later state is never inferred from an earlier one: a merged PR,
# green CI, Vercel READY, or HTTP 200 never sets state 4 on its own. State 4 needs a
# check that matches the work category, collected by the verifier (not the
# executor's SUCCESS text) and covering the task's acceptance criteria.
# ---------------------------------------------------------------------------
import json
import time
import os
import subprocess
from pathlib import Path

STATE_KEYS = ("opened", "merged", "deployed", "functional", "result")
CATEGORIES = ("ui", "backend", "native", "tests_infra", "docs", "distribution", "external")

# Check types that count as functional proof for each category. HTTP status, Vercel
# READY and a green CI run on a UI/backend change are deliberately absent.
FUNCTIONAL_CHECKS = {
    "ui": {"ui_dom", "ui_screenshot", "ui_interaction"},
    "backend": {"api_probe"},
    "native": {"native_build", "native_tests", "platform_check"},
    "tests_infra": {"ci_tests", "build_check", "ops_check"},
    "docs": {"doc_content"},
    "distribution": {"listing_content", "submission_receipt"},
    "external": {"receipt"},
}
NOT_FUNCTIONAL_CHECKS = frozenset({"http_status", "reachable", "vercel_ready", "ci_green", "pr_merged", "success_text"})
# Where the check must have run for the category.
FUNCTIONAL_TARGETS = {
    "ui": {"production"},
    "backend": {"production"},
    "native": {"ci", "device", "simulator"},
    "tests_infra": {"ci", "local"},
    "docs": {"default_branch", "production"},
    "distribution": {"public"},
    "external": {"external"},
}
DEPLOY_REQUIRED = {"ui", "backend"}
RESULT_DEFAULT_NA = {"docs", "tests_infra", "native"}

UI_PATH_RE = re.compile(r"(\.(tsx|jsx|vue|svelte|css|scss|html)$|(^|/)(app|pages|components|src/web|src/ui|public|site)/)", re.I)
BACKEND_PATH_RE = re.compile(r"((^|/)(api|server|functions|routes|lib/.*\.server)(/|\.)|\.sql$|openapi\.json$)", re.I)
NATIVE_PATH_RE = re.compile(r"((^|/)(ios|android|native)/|app\.json$|eas\.json$|metro\.config|\.(swift|kt|java)$|expo)", re.I)
DOC_PATH_RE = re.compile(r"(\.(md|mdx|txt|rst)$|(^|/)docs/|^LICENSE)", re.I)
TEST_PATH_RE = re.compile(r"((^|/)(tests?|__tests__|e2e|spec)(/|$)|\.(test|spec)\.[jt]sx?$|test_.*\.py$)", re.I)
INFRA_PATH_RE = re.compile(r"((^|/)\.github/|(^|/)scripts?/|\.sh$|(^|/)(install|Makefile|Dockerfile)|package(-lock)?\.json$|jest\.|\.ya?ml$|\.tsv$|\.log$)", re.I)
MEDIA_PATH_RE = re.compile(r"\.(png|jpe?g|gif|webp|webm|mp4|svg)$", re.I)

CLAIM_FUNCTIONAL_RE = re.compile(
    r"\b(functionally verified|feature (?:is )?(?:working|live)|works? in production|confirmed working|"
    r"tested live|verified live|live feature|working live|end[- ]to[- ]end verified)\b",
    re.I,
)


def categorize(files: list[str] | None = None, text: str = "", declared: str = "") -> str:
    """Pick the work category from changed files, then task type. First match wins in
    this order: declared, distribution/external wording, native, backend, ui, tests/infra, docs.
    Media-only changes (screenshots in a PR) do not decide the category."""
    if declared and declared.lower() in CATEGORIES:
        return declared.lower()
    low = (text or "").lower()
    paths = [f for f in (files or []) if f and not MEDIA_PATH_RE.search(f)]
    if not paths:
        if re.search(r"\b(submit|listing|listed|directory|launch (?:post|on)|product hunt|reddit post|publish(?:ed)? (?:to|on))\b", low):
            return "distribution"
        if re.search(r"\b(applied|application|sent email|invoice|payment|purchase|order|receipt|signed up)\b", low):
            return "external"
        return "tests_infra"
    if any(NATIVE_PATH_RE.search(p) for p in paths):
        return "native"
    if any(BACKEND_PATH_RE.search(p) and not TEST_PATH_RE.search(p) for p in paths):
        return "backend"
    if any(UI_PATH_RE.search(p) and not TEST_PATH_RE.search(p) and not DOC_PATH_RE.search(p) for p in paths):
        return "ui"
    non_doc = [p for p in paths if not DOC_PATH_RE.search(p)]
    if not non_doc:
        return "docs"
    return "tests_infra"


def extract_criteria(task_md: str) -> list[str]:
    """Acceptance criteria from TASK.md: bullet or numbered lines under an
    'Acceptance' / 'Success criteria' / 'Done when' heading. The executor's RESULT
    text is never a source."""
    out: list[str] = []
    active = False
    for raw in (task_md or "").splitlines():
        line = raw.strip()
        if re.match(r"^#{1,6}\s*(acceptance|success criteria|done when|definition of done)", line, re.I) or \
           re.match(r"^\*{0,2}(acceptance(?: criteria)?|success criteria|done when)\*{0,2}\s*:?\s*$", line, re.I):
            active = True
            continue
        if active and re.match(r"^#{1,6}\s", line):
            active = False
        if active:
            m = re.match(r"^(?:[-*]|\d+[.)])\s+(.*\S)", line)
            if m:
                out.append(m.group(1).strip())
    return out


def _s(status: str, evidence: str = "", link: str = "", reason: str = "") -> dict[str, str]:
    return {"status": status, "evidence": evidence, "link": link, "reason": reason}


def _functional_state(category: str, ev: dict[str, Any], criteria: list[str], deployed_ok: bool) -> dict[str, str]:
    func = ev.get("functional") or {}
    if not func:
        return _s("unverified", reason=ev.get("functional_skipped") or f"no {category} functional check recorded")
    check = str(func.get("check") or "").lower()
    if check in NOT_FUNCTIONAL_CHECKS:
        return _s("unverified", reason=f"{check} is not functional proof for {category}")
    if check not in FUNCTIONAL_CHECKS[category]:
        return _s("unverified", reason=f"check {check or 'missing'} does not match category {category} (needs one of {sorted(FUNCTIONAL_CHECKS[category])})")
    if not func.get("passed"):
        return _s("unverified", reason=f"{check} did not pass: {func.get('detail') or 'no detail'}")
    if func.get("collected_by") in (None, "", "executor") or func.get("independent") is False:
        return _s("unverified", reason="functional evidence was not collected by the independent verifier")
    target = str(func.get("target") or "").lower()
    if target not in FUNCTIONAL_TARGETS[category]:
        return _s("unverified", reason=f"check ran against {target or 'unknown'}, needs {sorted(FUNCTIONAL_TARGETS[category])}")
    if category in DEPLOY_REQUIRED and not deployed_ok:
        return _s("unverified", reason="no production deployment of the merge commit to check against")
    if category == "tests_infra" and not (func.get("relevant_tests") or []):
        return _s("unverified", reason="no relevant tests named; a green run alone is not proof")
    if category == "docs" and not (func.get("matched") or []):
        return _s("unverified", reason="no intended content found at the documented location")
    link = str(func.get("link") or func.get("url") or "")
    if not link:
        return _s("unverified", reason="functional evidence has no link")
    if category in {"ui", "backend", "distribution", "external", "native"}:
        need = criteria
        if not need:
            return _s("unverified", reason="no acceptance criteria declared in TASK.md, so there is nothing to check against")
        met = {str(c).strip().lower() for c in (func.get("criteria_met") or [])}
        missing = [c for c in need if c.strip().lower() not in met]
        if missing:
            return _s("unverified", reason=f"{len(missing)} of {len(need)} acceptance criteria not shown met")
    return _s("verified", evidence=f"{check} on {target}: {func.get('detail') or 'passed'}", link=link)


def five_states(
    text: str = "",
    evidence: dict[str, Any] | None = None,
    files: list[str] | None = None,
    task_md: str = "",
) -> dict[str, Any]:
    """Return category plus the five states, each verified/unverified/n/a with evidence.

    evidence may carry everything classify() takes plus:
      category: explicit override
      criteria: list of acceptance criteria (otherwise parsed from task_md)
      opened: {link}                       non-PR creation (listing, submission, send)
      published: {url, content_ok}         distribution listing exists
      functional: {check, passed, target, collected_by, link, detail,
                   criteria_met, relevant_tests, matched}
      result: {metric, value, source, link}
      result_expected: False               marks state 5 not applicable
    """
    ev = evidence or {}
    files = files or ev.get("files")
    base = classify(text, ev)
    category = categorize(files, f"{text}\n{task_md}", str(ev.get("category") or ""))
    criteria = list(ev.get("criteria") or extract_criteria(task_md))
    notes = list(base["notes"])
    out: dict[str, Any] = {"category": category, "criteria": criteria, "reachable": bool(base["live_works"])}

    # 1 opened or created
    if base["pr_opened"]:
        out["opened"] = _s("verified", "PR opened", base["pr_url"])
    elif (ev.get("opened") or {}).get("link"):
        out["opened"] = _s("verified", "created", ev["opened"]["link"])
    else:
        out["opened"] = _s("unverified", reason="no PR URL or creation link")

    # 2 merged or accepted
    if base["pr_merged"]:
        out["merged"] = _s("verified", f"{base['merge_sha']} on {base['merge_base']}", base["pr_url"])
    elif category in ("distribution", "external") and not base["pr_opened"]:
        acc = ev.get("accepted") or {}
        out["merged"] = _s("verified", "accepted", acc["link"]) if acc.get("link") else _s("n/a", reason="no merge step for this work")
    else:
        out["merged"] = _s("unverified", reason="; ".join(n for n in notes if "merge" in n) or "no default-branch merge commit")

    # 3 deployed or published
    if category in DEPLOY_REQUIRED:
        if base["deploy_ready"]:
            out["deployed"] = _s("verified", f"READY {base['deploy_env']} sha={base['deploy_sha']}", base["live_url"])
        else:
            out["deployed"] = _s("unverified", reason="; ".join(n for n in notes if "deploy" in n or "READY" in n) or "no production READY evidence for the merge commit")
    elif category == "distribution":
        pub = ev.get("published") or {}
        if pub.get("url") and is_production_url(pub["url"]) and pub.get("content_ok"):
            out["deployed"] = _s("verified", "listing published", pub["url"])
        else:
            out["deployed"] = _s("unverified", reason="no public listing URL with content check")
    else:
        out["deployed"] = _s("n/a", reason=f"{category} work has no deploy step")

    deployed_ok = out["deployed"]["status"] == "verified"
    # 4 functionally verified. Never from merged, READY, CI or HTTP alone.
    out["functional"] = _functional_state(category, ev, criteria, deployed_ok)
    if base["live_works"] and out["functional"]["status"] != "verified" and category in DEPLOY_REQUIRED:
        notes.append("production responded (HTTP) but that is reachability, not proof the feature works")

    # 5 measurable user or economic result
    res = ev.get("result") or {}
    if res.get("metric") and res.get("value") is not None and (res.get("source") or res.get("link")):
        out["result"] = _s("verified", f"{res['metric']}={res['value']}", str(res.get("link") or res.get("source")))
    elif ev.get("result_expected") is False or category in RESULT_DEFAULT_NA:
        out["result"] = _s("n/a", reason="no direct user or economic metric expected")
    else:
        out["result"] = _s("unverified", reason="no measured result yet")

    over = list(base["overclaims"])
    if (CLAIM_FUNCTIONAL_RE.search(text or "") or CLAIM_LIVE_RE.search(text or "")) and out["functional"]["status"] != "verified":
        over.append("claimed the feature works without a type-matched functional check")
    out["overclaims"] = over
    out["notes"] = notes
    out["base"] = base
    return out


def delivery_summary(fs: dict[str, Any]) -> str:
    """One line used by the Task Board Result, RESULT blocks, and reports so every
    surface uses the same words."""
    def tag(key: str) -> str:
        st = fs[key]["status"]
        return {"verified": "yes", "unverified": "UNVERIFIED", "n/a": "n/a"}[st]
    line = (f"[{fs['category']}] opened={tag('opened')} merged={tag('merged')} deployed={tag('deployed')} "
            f"functional={tag('functional')} result={tag('result')}")
    if fs.get("overclaims"):
        line += f" OVERSTATED({len(fs['overclaims'])})"
    return line


def summarize_five(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts per state: verified / unverified / n/a. Reachable (HTTP only) is
    reported on its own and is never added to functional."""
    counts = {k: {"verified": 0, "unverified": 0, "n/a": 0} for k in STATE_KEYS}
    cats: dict[str, int] = {}
    reach = 0
    over = []
    for r in rows:
        for k in STATE_KEYS:
            counts[k][r[k]["status"]] += 1
        cats[r["category"]] = cats.get(r["category"], 0) + 1
        reach += 1 if r.get("reachable") else 0
        if r.get("overclaims"):
            over.append({"key": r.get("key", ""), "reason": "; ".join(r["overclaims"])})
    return {"total": len(rows), "states": counts, "categories": cats, "reachable_http_only": reach, "overstated": over}


# Cache: unchanged features are not reverified. Key is category + commit.
def cache_path(queue: Path | None = None) -> Path:
    root = Path(queue or os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
    return root / "state" / "delivery_verify_cache.json"


def cache_key(category: str, repo: str, merge_sha: str, deploy_sha: str = "") -> str:
    return f"v2|{category}|{repo}|{(merge_sha or '')[:12]}|{(deploy_sha or '')[:12]}"


def cache_get(key: str, queue: Path | None = None) -> dict[str, Any] | None:
    try:
        return json.loads(cache_path(queue).read_text()).get(key)
    except Exception:
        return None


def cache_put(key: str, record: dict[str, Any], queue: Path | None = None) -> None:
    p = cache_path(queue)
    try:
        data = json.loads(p.read_text())
    except Exception:
        data = {}
    # Only verified or definitively-failed checks are cached, never errors.
    data[key] = record
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(p)


# ---- evidence collection (cheapest reliable check per category) -------------
PRODUCTS = {
    "SafeDose": {"project": "safe-dose", "url": "https://safedose.exampleowner.com"},
    "vouch": {"project": "vouch", "url": "https://vouch.exampleowner.com"},
    "ScreenHawk": {"project": "screenhawk", "url": "https://screenhawk-three.vercel.app"},
    "TempleToss": {"project": "temple-toss", "url": "https://temple-toss.vercel.app"},
    "reddit-analytics": {"project": "reddit-analytics", "url": "https://reddit-analytics-nu.vercel.app"},
    "tiktok-ban-site": {"project": "tiktok-ban-site", "url": "https://www.didtiktokgetbanned.com"},
    "example-owner-site": {"project": "example-owner-site", "url": "https://exampleowner.com"},
    "AI-Research-2": {"project": "ai-research-2", "url": "https://ai-research-2.vercel.app"},
    "AI-Research-3": {"project": "ai-research-3", "url": "https://ai-research-3.vercel.app"},
}


def _run(args: list[str], timeout: int = 40) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True).stdout


def _gh_json(path: str) -> Any:
    return json.loads(_run(["gh", "api", path]))


def _http(url: str, timeout: int = 15, method: str = "GET", body: str | None = None) -> tuple[int, str]:
    import urllib.request
    import urllib.error
    req = urllib.request.Request(url, method=method, data=body.encode() if body else None,
                                 headers={"User-Agent": "delivery-verify/1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(600_000).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read(20_000).decode("utf-8", "ignore")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def quoted_expectations(criteria: list[str]) -> dict[str, list[str]]:
    """Map each criterion to the quoted strings in it, the text/element to look for."""
    return {c: re.findall(r"[\"'`]([^\"'`]{3,120})[\"'`]", c) for c in criteria}


CI_BAD = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}


def head_ci_state(repo_full: str, head_sha: str, gh_json=_gh_json) -> dict[str, Any]:
    """t1265 false-success fix: CI on the PR's head SHA. green only when at least one check ran and
    every check run and commit status on that SHA concluded successfully (skipped/neutral allowed)."""
    if not head_sha:
        return {"sha": "", "state": "unknown", "detail": "no head sha"}
    runs = (gh_json(f"repos/{repo_full}/commits/{head_sha}/check-runs?per_page=100") or {}).get("check_runs", []) or []
    try:
        combined = gh_json(f"repos/{repo_full}/commits/{head_sha}/status") or {}
    except Exception:  # noqa: BLE001
        combined = {}
    statuses = combined.get("statuses") or []
    bad = [r.get("name") for r in runs if r.get("status") == "completed" and (r.get("conclusion") or "") in CI_BAD]
    bad += [x.get("context") for x in statuses if x.get("state") in ("failure", "error")]
    pending = [r.get("name") for r in runs if r.get("status") != "completed"]
    pending += [x.get("context") for x in statuses if x.get("state") == "pending"]
    ran = [r for r in runs if (r.get("conclusion") or "") not in ("skipped", "neutral")] + statuses
    if bad:
        state = "red"
    elif pending:
        state = "pending"
    elif not ran:
        state = "none"
    else:
        state = "green"
    link = next((r.get("html_url") for r in runs if r.get("name") in (bad + pending)), "") or (runs[0].get("html_url", "") if runs else "")
    return {"sha": head_sha, "state": state, "failing": [b for b in bad if b][:8], "pending": [x for x in pending if x][:8],
            "checks": len(runs) + len(statuses), "link": link,
            "detail": f"head {head_sha[:7]}: {state} ({len(runs) + len(statuses)} checks; failing {bad[:3]}; pending {pending[:3]})"}


def collect_pr_evidence(repo_full: str, number: int, task_md: str = "", probes: list[dict[str, Any]] | None = None,
                        http=_http, gh_json=_gh_json, run=_run, queue: Path | None = None) -> dict[str, Any]:
    """Gather evidence for one PR with gh, Vercel and curl-class checks. No model calls.
    Everything here is verifier-collected (collected_by=delivery_outcomes.audit)."""
    owner, repo = repo_full.split("/", 1)
    pr = gh_json(f"repos/{repo_full}/pulls/{number}")
    default = (gh_json(f"repos/{repo_full}")).get("default_branch", "main")
    files = [f["filename"] for f in gh_json(f"repos/{repo_full}/pulls/{number}/files?per_page=100")]
    merge_sha = pr.get("merge_commit_sha") or ""
    evidence: dict[str, Any] = {
        "pr": {"url": pr["html_url"], "merged": bool(pr.get("merged")), "merge_sha": merge_sha if pr.get("merged") else "",
               "base": pr["base"]["ref"], "default_branch": default},
        "files": files,
    }
    if not pr.get("merged"):
        try:
            evidence["head_ci"] = head_ci_state(repo_full, (pr.get("head") or {}).get("sha", ""), gh_json=gh_json)
        except Exception as e:  # noqa: BLE001
            evidence["head_ci"] = {"sha": (pr.get("head") or {}).get("sha", ""), "state": "unknown", "detail": f"ci lookup failed: {str(e)[:120]}"}
    # TASK.md may declare "Category: ui" and "Page: /docs" (a mixed PR, or a feature off the homepage).
    m_cat = re.search(r"(?im)^\s*Category:\s*(ui|backend|native|tests_infra|docs|distribution|external)\b", task_md or "")
    m_page = re.search(r"(?im)^\s*Page:\s*(/\S*)", task_md or "")
    page_path = m_page.group(1) if m_page else "/"
    category = categorize(files, f"{pr.get('title','')}\n{pr.get('body','')}\n{task_md}", m_cat.group(1).lower() if m_cat else "")
    evidence["category"] = category
    criteria = extract_criteria(task_md)
    key = cache_key(category, repo_full, merge_sha, "|".join(criteria)[:200])
    cached = cache_get(key, queue) if pr.get("merged") else None
    if cached and cached.get("functional", {}).get("passed"):
        evidence["functional"] = dict(cached["functional"], cached=True)
        evidence["deploy"] = cached.get("deploy") or {}
        evidence["live"] = cached.get("live") or {}
        return evidence
    prod = PRODUCTS.get(repo)
    if pr.get("merged") and prod and category in DEPLOY_REQUIRED:
        try:
            ls = json.loads(run(["vercel", "ls", prod["project"], "--environment", "production", "--status", "READY", "--json"]))
            for d in (ls.get("deployments") or [])[:30]:
                sha = (d.get("meta") or {}).get("githubCommitSha") or ""
                if not sha:
                    continue
                try:
                    cmp = gh_json(f"repos/{repo_full}/compare/{merge_sha}...{sha}")
                    contains = cmp.get("status") in ("ahead", "identical")
                except Exception:  # noqa: BLE001
                    contains = sha.startswith(merge_sha[:7])
                if contains:
                    evidence["deploy"] = {"environment": "production", "state": "READY", "sha": sha, "contains_commit": True}
                    break
        except Exception as e:  # noqa: BLE001
            evidence["deploy_error"] = str(e)[:200]
        code, _body = http(prod["url"] + "/")
        evidence["live"] = {"url": prod["url"] + "/", "http_status": code, "body_ok": code != 0}
    func = None
    if pr.get("merged"):
        if category == "docs":
            matched, missing = [], []
            for f in files:
                if not DOC_PATH_RE.search(f) or MEDIA_PATH_RE.search(f):
                    continue
                try:
                    raw = run(["gh", "api", f"repos/{repo_full}/contents/{f}?ref={default}", "-H", "Accept: application/vnd.github.raw"])
                except Exception:  # noqa: BLE001
                    missing.append(f)
                    continue
                patch = next((x.get("patch", "") for x in gh_json(f"repos/{repo_full}/pulls/{number}/files?per_page=100") if x["filename"] == f), "")
                added = [l[1:].strip() for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++") and len(l.strip()) > 12]
                hit = [a for a in added if a in raw]
                (matched if hit and len(hit) >= max(1, len(added) // 2) else missing).append(f)
            func = {"check": "doc_content", "target": "default_branch", "passed": bool(matched) and not missing,
                    "matched": matched, "detail": f"{len(matched)} files with intended text on {default}; missing {missing}",
                    "link": f"https://github.com/{repo_full}/blob/{merge_sha}/{matched[0]}" if matched else ""}
        elif category in ("tests_infra", "native"):
            runs = gh_json(f"repos/{repo_full}/actions/runs?head_sha={merge_sha}&per_page=20").get("workflow_runs", [])
            ci = next((r for r in runs if r.get("name") == "CI"), None) or (runs[0] if runs else None)
            tests = [f for f in files if TEST_PATH_RE.search(f) or re.search(r"(^|/)\.github/workflows/", f)]
            if ci:
                ok = ci.get("status") == "completed" and ci.get("conclusion") == "success"
                chk = "native_tests" if category == "native" else "ci_tests"
                func = {"check": chk, "target": "ci", "passed": ok, "relevant_tests": tests,
                        "detail": f"CI {ci.get('conclusion') or ci.get('status')} on {merge_sha[:7]}, tests {tests[:5]}", "link": ci["html_url"]}
        elif category == "ui" and prod:
            exp = quoted_expectations(criteria)
            wanted = [s for ss in exp.values() for s in ss]
            if not wanted:
                evidence["functional_skipped"] = "TASK.md has no acceptance criterion with quoted text to look for; add one (and a Page: line) so the DOM check can run"
            code, body = http(prod["url"] + page_path) if wanted else (0, "")
            hits = [s for s in wanted if s in body]
            func = None if not wanted else {"check": "ui_dom", "target": "production", "passed": bool(wanted) and len(hits) == len(wanted),
                    "criteria_met": [c for c, ss in exp.items() if ss and all(s in body for s in ss)],
                    "detail": f"{len(hits)}/{len(wanted)} expected strings in prerendered HTML (client-only text needs a browser check)",
                    "link": prod["url"] + page_path}
        elif category == "backend" and prod and probes:
            met, bad = [], []
            for p in probes:
                code, body = http(prod["url"] + p["path"], method=p.get("method", "GET"), body=p.get("body"))
                good = code == p.get("status", 200) and all(s in body for s in p.get("contains", []))
                (met if good else bad).append(p.get("criterion") or p["path"])
            func = {"check": "api_probe", "target": "production", "passed": bool(met) and not bad, "criteria_met": met,
                    "detail": f"{len(met)} probes ok, {len(bad)} failed", "link": prod["url"] + probes[0]["path"]}
    if func:
        func["collected_by"] = "delivery_outcomes.audit"
        func["independent"] = True
        evidence["functional"] = func
        verified = _functional_state(category, evidence, criteria, bool((evidence.get("deploy") or {}).get("contains_commit")))["status"] == "verified"
        if verified and merge_sha:
            cache_put(key, {"functional": func, "deploy": evidence.get("deploy"), "live": evidence.get("live")}, queue)
    return evidence


def audit_pr(repo_full: str, number: int, task_md: str = "", probes=None, **kw) -> dict[str, Any]:
    ev = collect_pr_evidence(repo_full, number, task_md, probes, **kw)
    fs = five_states(f"{ev['pr']['url']}", ev, ev.get("files"), task_md)
    fs["key"] = f"{repo_full}#{number}"
    fs["summary"] = delivery_summary(fs)
    return fs


def _read(p: Path, limit: int = 40000) -> str:
    try:
        return p.read_text(errors="ignore")[:limit]
    except OSError:
        return ""


def _worst(statuses: list[str]) -> str:
    if "unverified" in statuses:
        return "unverified"
    if "verified" in statuses:
        return "verified"
    return "n/a"


def task_delivery(folder) -> dict[str, Any]:
    """Five states for one task folder. Reads RESULT.md, TASK.md (acceptance criteria)
    and DELIVERY.json (verifier-collected evidence, one entry per PR). With no
    DELIVERY.json the PR states are computed from text alone, so everything past
    'opened' stays unverified. Used by the Task Board, batch_report, distribution
    log and the morning proof so all of them say the same thing."""
    folder = Path(folder)
    result = _read(folder / "RESULT.md")
    task_md = _read(folder / "TASK.md")
    try:
        saved = json.loads(_read(folder / "DELIVERY.json") or "{}")
    except ValueError:
        saved = {}
    entries = saved.get("prs") or []
    prs = parse_pr_urls(result)
    rows = []
    if entries:
        for e in entries:
            ev = e.get("evidence") or {}
            rows.append(five_states(result, ev, ev.get("files"), task_md))
    else:
        rows.append(five_states(result, saved.get("evidence") or {}, None, task_md))
    if len(rows) == 1:
        fs = rows[0]
    else:
        fs = dict(rows[0])
        for k in STATE_KEYS:
            worst = _worst([r[k]["status"] for r in rows])
            pick = next((r[k] for r in rows if r[k]["status"] == worst), rows[0][k])
            fs[k] = pick
        fs["overclaims"] = sorted({o for r in rows for o in r["overclaims"]})
    fs["key"] = folder.name
    fs["pr_count"] = max(len(prs), len(entries))
    fs["summary"] = delivery_summary(fs)
    return fs


def ensure_delivery_evidence(folder, collector=None) -> bool:
    """Verifier step: for each PR in RESULT.md, collect evidence (gh, Vercel, curl-class,
    cached) and write DELIVERY.json. Network failures leave states unverified. Returns
    True when a file was written."""
    folder = Path(folder)
    result = _read(folder / "RESULT.md")
    prs = parse_pr_urls(result)
    if not prs:
        # t1553u (Nov 26 2026): RESULT.md often says "PR #202" and keeps the URL in pr.tsv. Without this
        # fallback no evidence was collected and a real merge (vouch #202, 97872b7) was failed as an overclaim.
        # The URL only selects which PR to audit; merged state still comes from GitHub.
        for name in ("pr.tsv", "evidence/pr.tsv"):
            prs = parse_pr_urls(_read(folder / name))
            if prs:
                break
    if not prs:
        # t1553u (Nov 27 2026): retries of fix-pr-vouch-245 wrote "PR #245 was squash-merged" with no URL and no
        # pr.tsv, so a real merge (vouch 95d37e9) failed as an overclaim and the ticket hit NEEDS_ATTENTION.
        # Resolve bare PR numbers named in RESULT.md against PR URLs the TASK.md itself gave. Only matching
        # numbers are audited; merged state still comes from GitHub.
        nums = {int(n) for n in re.findall(r"(?i)(?:\bPR|pull request|pull)\s*#?\s*(\d+)", result)}
        nums |= {int(n) for n in re.findall(r"(?<![\w/])#(\d{1,6})\b", result)}
        if nums:
            prs = [p for p in parse_pr_urls(_read(folder / "TASK.md")) if p["number"] in nums]
    if not prs or os.environ.get("DELIVERY_AUDIT") == "0":
        return False
    out = folder / "DELIVERY.json"
    if out.exists() and out.stat().st_mtime >= (folder / "RESULT.md").stat().st_mtime:
        # Fresh enough unless a PR was unmerged when collected and 15 minutes have passed.
        try:
            saved = json.loads(_read(out) or "{}")
            open_pr = any(not ((e.get("evidence") or {}).get("pr") or {}).get("merged") for e in saved.get("prs") or [])
        except ValueError:
            open_pr = True
        if not (open_pr and time.time() - out.stat().st_mtime > 900):
            return False
    collector = collector or collect_pr_evidence
    task_md = _read(folder / "TASK.md")
    entries = []
    for pr in prs[:6]:
        try:
            ev = collector(f"{pr['owner']}/{pr['repo']}", pr["number"], task_md)
        except Exception as e:  # noqa: BLE001
            ev = {"error": str(e)[:200], "pr": {"url": pr["url"]}}
        entries.append({"pr": pr["url"], "evidence": ev})
    out.write_text(json.dumps({"collected_by": "delivery_outcomes.audit", "prs": entries}, indent=1))
    return True


def delivery_for_window(queue, start_ts: float, end_ts: float) -> dict[str, Any]:
    """Aggregate five states over SUCCESS task folders finished in [start, end).
    Offline: reads DELIVERY.json only, never the network, so a scheduled report
    cannot hang. PR tasks with no verifier evidence yet are counted as 'unevidenced'
    (their states are unknown, never counted as verified); tasks with no PR are 'other'."""
    queue = Path(queue)
    rows = []
    other = 0
    unevidenced = 0
    roots = [queue.parent, queue / "ready"]
    seen = set()
    for root in roots:
        for d in root.glob("T-*"):
            if not d.is_dir() or d.name in seen:
                continue
            seen.add(d.name)
            rp = d / "RESULT.md"
            try:
                m = rp.stat().st_mtime
            except OSError:
                continue
            if not (start_ts <= m < end_ts) or not _read(rp, 400).upper().startswith("STATUS: SUCCESS"):
                continue
            if not (parse_pr_urls(_read(rp)) or (d / "DELIVERY.json").exists()):
                other += 1
                continue
            if not (d / "DELIVERY.json").exists():
                unevidenced += 1  # claims exist but the verifier has not collected evidence yet
                continue
            rows.append(task_delivery(d))
    five = summarize_five(rows) if rows else {"total": 0, "states": {k: {"verified": 0, "unverified": 0, "n/a": 0} for k in STATE_KEYS}, "categories": {}, "reachable_http_only": 0, "overstated": []}
    counts = {
        "reported": len(rows),
        "opened": five["states"]["opened"]["verified"],
        "merged": five["states"]["merged"]["verified"],
        "deployed": five["states"]["deployed"]["verified"],
        "live": five["reachable_http_only"],
    }
    return {"reported": len(rows), "counts": counts, "five": five, "overstated": five["overstated"],
            "other_success_tasks": other, "unevidenced": unevidenced}


def backfill(queue, start_ts: float, end_ts: float, workers: int = 6, collector=None) -> dict[str, int]:
    """Collect delivery evidence for SUCCESS task folders finished in the window that
    name PRs but have no DELIVERY.json. Each unique PR is collected once and shared.
    Runs from the dispatcher verify gate for new tasks; this covers earlier ones."""
    from concurrent.futures import ThreadPoolExecutor
    queue = Path(queue)
    collector = collector or collect_pr_evidence
    todo = []
    for root in (queue.parent, queue / "ready"):
        for d in root.glob("T-*"):
            rp = d / "RESULT.md"
            try:
                m = rp.stat().st_mtime
            except OSError:
                continue
            if d.is_dir() and start_ts <= m < end_ts and not (d / "DELIVERY.json").exists() \
                    and _read(rp, 400).upper().startswith("STATUS: SUCCESS") and parse_pr_urls(_read(rp)):
                todo.append(d)
    prs: dict[str, Any] = {}
    for d in todo:
        for pr in parse_pr_urls(_read(d / "RESULT.md"))[:6]:
            prs.setdefault(pr["url"], (pr, _read(d / "TASK.md")))

    def one(item):
        url, (pr, task_md) = item
        try:
            return url, collector(f"{pr['owner']}/{pr['repo']}", pr["number"], task_md)
        except Exception as e:  # noqa: BLE001
            return url, {"error": str(e)[:200], "pr": {"url": url}}

    with ThreadPoolExecutor(workers) as ex:
        collected = dict(ex.map(one, prs.items()))
    for d in todo:
        entries = [{"pr": pr["url"], "evidence": collected[pr["url"]]} for pr in parse_pr_urls(_read(d / "RESULT.md"))[:6]]
        (d / "DELIVERY.json").write_text(json.dumps({"collected_by": "delivery_outcomes.backfill", "prs": entries}, indent=1))
    return {"tasks": len(todo), "unique_prs": len(prs)}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Five-state delivery audit (gh, Vercel, type-matched checks)")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("audit", help="audit one PR: REPO NUMBER [--task TASK.md] [--probes probes.json]")
    a.add_argument("repo"); a.add_argument("number", type=int)
    a.add_argument("--task", default=""); a.add_argument("--probes", default="")
    b = sub.add_parser("backfill", help="collect evidence for recent PR tasks that lack DELIVERY.json")
    b.add_argument("--hours", type=float, default=12.0)
    f = sub.add_parser("audit-task", help="collect evidence for a task folder and write DELIVERY.json")
    f.add_argument("folder"); f.add_argument("--force", action="store_true")
    args = ap.parse_args()
    if args.cmd == "audit":
        task_md = _read(Path(args.task)) if args.task else ""
        probes = json.loads(_read(Path(args.probes))) if args.probes else None
        out = audit_pr(args.repo, args.number, task_md, probes)
        print(json.dumps({k: out[k] for k in ("key", "category", "summary", *STATE_KEYS, "overclaims", "notes")}, indent=1))
    elif args.cmd == "backfill":
        now = time.time()
        print(json.dumps(backfill(Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue"), now - args.hours * 3600, now)))
    elif args.cmd == "audit-task":
        fol = Path(args.folder)
        if args.force and (fol / "DELIVERY.json").exists():
            (fol / "DELIVERY.json").unlink()
        wrote = ensure_delivery_evidence(fol)
        print(json.dumps({"wrote": wrote, **{k: v for k, v in task_delivery(fol).items() if k in ("key", "category", "summary", "overclaims")}}, indent=1))
    else:
        ap.print_help()
