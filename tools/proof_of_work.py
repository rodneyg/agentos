#!/usr/bin/env python3
"""Proof-of-work verification gate (rules/PROOF_OF_WORK_RULE.md, Dec 4 2026, Rodney, voice).

A task is not done because a process exited 0 or because a deploy id exists. It is done when a
type-specific smoke test shows the output works. Reference case: Vercel deploy
dpl_6rYcnwWR7B44ejC9AzXowFebPugW (phantom-personal) failed its build, yet its URL answered HTTP 200
for every path with a "Deployment has failed" page, assets included. The retry
dpl_Bv2PQbDznSgDoF7mh2fRjbrXRdF4 went live. A status code alone, a process exit, or an id alone was
misleading both ways. Only "does the live URL serve the app" is proof.

Proof types and what each check requires (all must pass):
  deploy          URL answers 200, body has the expected marker and none of the known failure-page markers,
                  and a key asset answers 200, is non-empty and is not an HTML page standing in for it
  code_pr         the PR exists, is not closed-unmerged, and its CI checks exist and are all green
  booking         a confirmation id that appears in a non-empty evidence file or an email lookup
  message_post    a well-formed permalink; reachable when the host is public; ts matches for Slack
  file_doc        the file exists, is non-empty, and contains each expected section
  data_migration  source and destination row counts match exactly (recounted from files when given)
  unknown         an explicit, specific proof field (never a bare "done")

Declare proof in PROOF.json in the ticket folder (or pass --spec JSON):
  {"type": "deploy", "url": "https://x.example/", "marker": "Hear What Happened", "assets": ["/style.css"]}
Evidence is written next to the ticket (PROOF_EVIDENCE.json) and summarised into the delegation log row.

Modes (state/PROOF_GATE_MODE, lines key=value; default warn when absent so temp queues and tests are unaffected):
  mode=enforce|warn       enforce turns a failed or missing proof into RUN_FAILED / refuses a success row
  unknown=enforce|warn    mode for tickets with no declared type and no recognised work type (default: follows mode)

CLI:
  proof_of_work.py check TASKDIR            run the gate on a ticket folder, print JSON, write PROOF_EVIDENCE.json
  proof_of_work.py check --spec '{...}'     run one spec
  proof_of_work.py mode                     print the current mode
  proof_of_work.py selftest                 run tests/test_proof_of_work.py
Exit codes: 0 pass, 1 fail, 2 no proof supplied.
Library: check_spec(spec, ...) -> dict, check_ticket(dir, ...) -> dict, dispatch_gate(dir, verdict, ...) -> dict.
No secrets are stored: URLs are stripped of query strings, bodies are never saved, only status and sizes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUEUE = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")

TYPES = ("deploy", "code_pr", "booking", "message_post", "file_doc", "data_migration", "unknown")
ALIASES = {
    "deploy": "deploy", "deployment": "deploy", "vercel": "deploy", "release": "deploy",
    "code_pr": "code_pr", "pr": "code_pr", "code-change": "code_pr", "code_change": "code_pr", "pull_request": "code_pr",
    "booking": "booking", "booking/appointment": "booking", "appointment": "booking", "reservation": "booking",
    "message_post": "message_post", "message": "message_post", "post": "message_post", "send": "message_post",
    "outreach-draft": "message_post", "message-post": "message_post",
    "file_doc": "file_doc", "file": "file_doc", "doc": "file_doc", "document": "file_doc", "file-ops": "file_doc",
    "data_migration": "data_migration", "migration": "data_migration", "data-migration": "data_migration",
    "unknown": "unknown",
    "capability": "capability", "closeout": "capability", "capability_closeout": "capability",
}
# Delegation-log task_type labels (rules/DELEGATION_LOG_RULE.md) that map to a proof type.
TASK_TYPE_MAP = {
    "booking/appointment": "booking", "errand/booking": "booking", "purchase-staging": "unknown",
    "code-change": "code_pr", "file-ops": "file_doc", "deploy": "deploy", "data-migration": "data_migration",
    "capability": "capability", "capability-closeout": "capability",
}
# Pages a host serves when the app is not there. Any of these in a "live" body is a failed deploy.
FAIL_MARKERS = (
    "Deployment has failed", "DEPLOYMENT_NOT_FOUND", "404: NOT_FOUND", "This deployment is temporarily paused",
    "Deployment is building", "This page will update once the build completes", "Protected by Vercel Authentication",
    "Application error: a server-side exception", "502 Bad Gateway", "503 Service Unavailable", "Site not found",
)
PLACEHOLDER_PROOF = {"", "done", "ok", "okay", "n/a", "na", "none", "tbd", "todo", "yes", "complete", "completed",
                     "finished", "success", "worked", "it worked", "verified", "tested", "looks good", "lgtm"}
GREEN = {"SUCCESS", "SKIPPED", "NEUTRAL"}
DASH_RE = re.compile("[\u2013\u2014]")
NETWORK_OFF = os.environ.get("PROOF_GATE_NETWORK", "1") == "0"
UA = "aq-proof-of-work/1"


# ------------------------------------------------------------------ small helpers
def _now():
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _result(type_, checks, spec=None, extra=None):
    ok = bool(checks) and all(c["ok"] for c in checks)
    failed = [c for c in checks if not c["ok"]]
    out = {
        "type": type_, "ok": ok, "checked_at": _now(),
        "reason": "" if ok else "; ".join(f"{c['name']}: {c['detail']}" for c in failed)[:500],
        "checks": checks,
        "spec_sha1": hashlib.sha1(json.dumps(spec or {}, sort_keys=True, default=str).encode()).hexdigest()[:12],
    }
    out.update(extra or {})
    return out


def _c(name, ok, detail):
    return {"name": name, "ok": bool(ok), "detail": str(detail)[:300]}


def _safe_url(url):
    """Drop query and fragment so evidence never stores tokens."""
    try:
        p = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, "", ""))
    except ValueError:
        return str(url)[:200]


def clean_reason(text, limit=300):
    """Log-safe text: no tabs, newlines or dashes the delegation log rejects."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = DASH_RE.sub("-", t)
    t = re.sub(r"(?i)\b(password|passcode|api[_ -]?key|secret|token)\s*[:=]\s*\S+", r"\1 [redacted]", t)
    return t[:limit]


def canonical_type(value):
    v = str(value or "").strip().lower().replace(" ", "_")
    return ALIASES.get(v) or ALIASES.get(v.replace("_", "-")) or ""


# ------------------------------------------------------------------ mode
def mode_config(queue=None):
    q = Path(queue or QUEUE)
    cfg = {"mode": "warn", "unknown": None}
    try:
        for line in (q / "state" / "PROOF_GATE_MODE").read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() in cfg and v.strip().lower() in ("enforce", "warn"):
                    cfg[k.strip()] = v.strip().lower()
            elif line.strip().lower() in ("enforce", "warn"):
                cfg["mode"] = line.strip().lower()
    except OSError:
        pass
    cfg["unknown"] = cfg["unknown"] or cfg["mode"]
    return cfg


# ------------------------------------------------------------------ deploy
def default_fetch(url, timeout=20):
    """GET url -> (status, content_type, body_bytes, final_url). Falls back to `vercel curl` for a
    deployment behind Vercel Authentication (the CLI is signed in on the Mini). Network errors raise."""
    if NETWORK_OFF:
        raise OSError("network disabled (PROOF_GATE_NETWORK=0)")
    status, ctype, body, final = _http_get(url, timeout)
    walled = status in (401, 403) or "Protected by Vercel Authentication" in body[:400].decode("utf-8", "ignore") \
        or "vercel.com/sso-api" in final
    host = urllib.parse.urlsplit(url).netloc
    if walled and host.endswith(".vercel.app") and shutil.which("vercel"):
        s2, c2, b2 = _vercel_curl(url, timeout)
        if s2:
            return s2, c2, b2, url
    return status, ctype, body, final


def _http_get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": UA})

    class NoSso(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if "vercel.com/sso-api" in newurl:
                return None
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(NoSso)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(2_000_000), r.geturl()
    except urllib.error.HTTPError as e:
        try:
            body = e.read(200_000)
        except Exception:  # noqa: BLE001
            body = b""
        return e.code, e.headers.get("Content-Type", "") if e.headers else "", body, url


def _vercel_curl(url, timeout):
    p = urllib.parse.urlsplit(url)
    origin = f"{p.scheme}://{p.netloc}"
    path = p.path or "/"
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "body"
        try:
            r = subprocess.run(["vercel", "curl", path, "--deployment", origin, "--", "-sS", "-m", str(timeout),
                                "-o", str(out), "-w", "%{http_code}|%{content_type}"],
                               capture_output=True, text=True, timeout=timeout + 40, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return 0, "", b""
        m = re.search(r"(\d{3})\|([^\n]*)\s*$", r.stdout or "")
        if not m or not out.exists():
            return 0, "", b""
        return int(m.group(1)), m.group(2).strip(), out.read_bytes()[:2_000_000]


def _discover_asset(html, base):
    for rx in (r'<link[^>]+rel=["\']?stylesheet["\']?[^>]*href=["\']?([^"\'\s>]+)', r'<script[^>]+src=["\']?([^"\'\s>]+)'):
        for m in re.finditer(rx, html, re.I):
            u = urllib.parse.urljoin(base, m.group(1))
            if urllib.parse.urlsplit(u).netloc == urllib.parse.urlsplit(base).netloc:
                return u
    return ""


def _asset_kind_ok(path, ctype):
    ct = (ctype or "").lower()
    ext = Path(urllib.parse.urlsplit(path).path).suffix.lower()
    if ext in (".html", ".htm", ""):
        return True, ""
    if "text/html" in ct:
        return False, f"served as text/html for {ext} (an error page standing in for the asset)"
    if ext == ".css" and "css" not in ct:
        return False, f"content-type {ct or 'missing'} for .css"
    if ext in (".js", ".mjs") and "javascript" not in ct and "ecmascript" not in ct:
        return False, f"content-type {ct or 'missing'} for {ext}"
    return True, ""


def check_deploy(spec, fetch=None):
    fetch = fetch or default_fetch
    checks = []
    url = str(spec.get("url") or "").strip()
    marker = spec.get("marker")
    markers = [marker] if isinstance(marker, str) else list(marker or [])
    markers = [m for m in markers if str(m).strip()]
    checks.append(_c("url declared", url.startswith(("http://", "https://")), _safe_url(url) or "no url in proof"))
    checks.append(_c("marker declared", bool(markers), "expected marker string required" if not markers else f"{len(markers)} marker(s)"))
    if not url.startswith(("http://", "https://")):
        return _result("deploy", checks, spec)
    try:
        status, ctype, body, final = fetch(url)
    except Exception as e:  # noqa: BLE001
        checks.append(_c("url reachable", False, f"{type(e).__name__}: {e}"))
        return _result("deploy", checks, spec, {"url": _safe_url(url)})
    text = body.decode("utf-8", "ignore") if isinstance(body, (bytes, bytearray)) else str(body)
    checks.append(_c("http 200", status == 200, f"HTTP {status}" + (" (auth wall, cannot see the app)" if status in (401, 403) else "")))
    checks.append(_c("body non-empty", len(text.strip()) > 0, f"{len(text)} bytes"))
    bad = [m for m in (list(FAIL_MARKERS) + list(spec.get("forbid") or [])) if m.lower() in text.lower()]
    checks.append(_c("no failure page", not bad, "failure-page text present: " + ", ".join(bad[:3]) if bad else "no failure-page text"))
    for m in markers:
        checks.append(_c("marker present", str(m).lower() in text.lower(), f"{str(m)[:60]!r} " + ("found" if str(m).lower() in text.lower() else "NOT found")))
    assets = list(spec.get("assets") or [])
    discovered = ""
    if not assets and status == 200:
        discovered = _discover_asset(text, final or url)
        if discovered:
            assets = [discovered]
    if not assets:
        checks.append(_c("key asset", False, "no key asset declared and none found in the page"))
    ok_assets = 0
    for a in assets[:6]:
        au = str(a) if str(a).startswith("http") else urllib.parse.urljoin(url, str(a))
        try:
            s, ct, b, _ = fetch(au)
        except Exception as e:  # noqa: BLE001
            checks.append(_c("key asset", False, f"{_safe_url(au)} {type(e).__name__}: {e}"))
            continue
        kind_ok, why = _asset_kind_ok(au, ct)
        good = s == 200 and len(b or b"") > 0 and kind_ok
        ok_assets += 1 if good else 0
        checks.append(_c("key asset", good, f"{urllib.parse.urlsplit(au).path} HTTP {s} {len(b or b'')} bytes {ct.split(';')[0]}" + (f" ({why})" if why else "")))
    return _result("deploy", checks, spec, {"url": _safe_url(url), "http_status": status,
                                            "assets_ok": f"{ok_assets}/{len(assets[:6])}", "asset_discovered": bool(discovered)})


# ------------------------------------------------------------------ code PR
def default_gh(args, timeout=45):
    if NETWORK_OFF:
        raise OSError("network disabled (PROOF_GATE_NETWORK=0)")
    r = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise OSError((r.stderr or r.stdout or "gh failed").strip()[:200])
    return r.stdout


PR_URL = re.compile(r"github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)")


def _parse_pr(ref):
    m = PR_URL.search(str(ref))
    if m:
        return m.group(1), m.group(2), m.group(3)
    m = re.match(r"^([\w.-]+)/([\w.-]+)#(\d+)$", str(ref).strip())
    return m.groups() if m else None


def latest_per_check(rollup):
    """Dec 4 2026 (zombie-loop fix): a workflow re-run on the same head (PR body edit, concurrency cancel) leaves
    older FAILURE/CANCELLED entries in statusCheckRollup next to the newer SUCCESS (SafeDose #859 pr-standard).
    Keep only the newest entry per check name so a superseded run does not block a green PR."""
    best = {}
    order = []
    for i, chk in enumerate(rollup):
        name = chk.get("name") or chk.get("context") or f"check-{i}"
        key = (name, chk.get("workflowName") or "")
        when = str(chk.get("completedAt") or chk.get("startedAt") or chk.get("createdAt") or "")
        if key not in best:
            order.append(key)
            best[key] = (when, i, chk)
        elif (when, i) >= best[key][:2]:
            best[key] = (when, i, chk)
    return [best[k][2] for k in order]


def check_code_pr(spec, gh=None):
    gh = gh or default_gh
    refs = spec.get("prs") or ([spec["pr"]] if spec.get("pr") else [])
    checks = []
    if not refs:
        return _result("code_pr", [_c("pr declared", False, "no PR reference in proof")], spec)
    seen = []
    ignored = 0
    for ref in refs[:10]:
        p = _parse_pr(ref)
        if not p:
            checks.append(_c("pr reference", False, f"cannot parse {str(ref)[:80]!r}"))
            continue
        owner, repo, num = p
        label = f"{owner}/{repo}#{num}"
        try:
            raw = gh(["pr", "view", num, "--repo", f"{owner}/{repo}", "--json",
                      "number,state,isDraft,url,headRefOid,mergedAt,statusCheckRollup"])
            pr = json.loads(raw)
        except Exception as e:  # noqa: BLE001
            checks.append(_c("pr exists", False, f"{label}: {type(e).__name__}: {str(e)[:120]}"))
            continue
        state = str(pr.get("state") or "").upper()
        checks.append(_c("pr exists", True, f"{label} {state}"))
        if state == "CLOSED" and spec.get("ignore_closed") and len(refs) > 1:
            # PR links inferred from RESULT.md include old references; a closed one is not this ticket's output.
            checks.append(_c("pr not closed unmerged", True, f"{label} closed reference ignored (inferred from RESULT.md)"))
            ignored += 1
            continue
        checks.append(_c("pr not closed unmerged", state in ("OPEN", "MERGED"), f"{label} state {state}"))
        rollup = latest_per_check(pr.get("statusCheckRollup") or [])
        if not rollup:
            checks.append(_c("ci green", False, f"{label}: no CI checks reported, green is not proven"))
        else:
            bad, pending = [], []
            for chk in rollup:
                # CheckRun has status+conclusion; StatusContext has state.
                concl = str(chk.get("conclusion") or "").upper()
                stat = str(chk.get("status") or chk.get("state") or "").upper()
                name = chk.get("name") or chk.get("context") or "check"
                if stat in ("PENDING", "QUEUED", "IN_PROGRESS", "WAITING", "EXPECTED") or (stat == "COMPLETED" and not concl):
                    pending.append(name)
                elif chk.get("__typename") == "StatusContext" or ("state" in chk and "conclusion" not in chk):
                    if stat not in ("SUCCESS",):
                        bad.append(f"{name}={stat}")
                elif concl not in GREEN:
                    bad.append(f"{name}={concl or stat}")
            detail = f"{label}: {len(rollup)} checks, " + ("all green" if not bad and not pending else
                                                           f"failing {bad[:3]} pending {pending[:3]}")
            checks.append(_c("ci green", not bad and not pending, detail))
        seen.append({"pr": label, "state": state, "head": str(pr.get("headRefOid") or "")[:10], "checks": len(rollup)})
    if refs and ignored >= len(refs[:10]):
        checks.append(_c("live pr", False, "every PR reference is closed, so no PR output exists"))
    return _result("code_pr", checks, spec, {"prs": seen})


# ------------------------------------------------------------------ booking
CONF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#-]{3,63}$")


def check_booking(spec, email_lookup=None, base=None):
    checks = []
    cid = str(spec.get("confirmation_id") or spec.get("confirmation") or "").strip()
    email_id = str(spec.get("email_id") or spec.get("thread_id") or "").strip()
    files = [Path(base or ".") / f if not Path(f).is_absolute() else Path(f) for f in (spec.get("evidence_files") or ([spec["evidence_file"]] if spec.get("evidence_file") else []))]
    checks.append(_c("confirmation declared", bool(cid or email_id), "confirmation id or email id required" if not (cid or email_id) else "declared"))
    if cid:
        checks.append(_c("confirmation id shape", bool(CONF_ID.match(cid)) and cid.lower() not in PLACEHOLDER_PROOF and not re.fullmatch(r"(?i)(pending|unknown|n/?a|none|tbd)", cid),
                         "looks like an id" if CONF_ID.match(cid) else f"{cid[:30]!r} is not an id"))
    found = False
    for f in files:
        try:
            ok = f.is_file() and f.stat().st_size > 0
            txt = f.read_text(errors="ignore") if ok else ""
        except OSError:
            ok, txt = False, ""
        hit = bool(ok and cid and cid.lower() in txt.lower())
        found = found or hit
        checks.append(_c("evidence file", ok and (hit or not cid), f"{f.name}: " + ("non-empty, id found" if hit else "non-empty" if ok else "missing or empty")))
    if email_id or (cid and email_lookup):
        if email_lookup is None:
            checks.append(_c("email lookup", False, "no email lookup available for an email id; attach the message text as an evidence file"))
        else:
            try:
                r = email_lookup(cid=cid, email_id=email_id)
            except Exception as e:  # noqa: BLE001
                r = False
                checks.append(_c("email lookup", False, f"{type(e).__name__}: {e}"))
            else:
                found = found or bool(r)
                checks.append(_c("email lookup", bool(r), "confirmation email found" if r else "no matching email"))
    if cid and not found:
        checks.append(_c("confirmation found", False, "confirmation id not found in any evidence file or email"))
    elif not cid and not files and not email_id:
        pass
    return _result("booking", checks, spec, {"confirmation_id": cid[:40]})


# ------------------------------------------------------------------ message or post
PERMALINKS = (
    ("slack", re.compile(r"^https://[\w.-]+\.slack\.com/archives/[A-Z0-9]+/p(\d{10})(\d{6})(?:\?.*)?$"), False),
    ("x", re.compile(r"^https://(?:www\.)?(?:x|twitter)\.com/\w+/status/(\d{5,25})(?:\?.*)?$"), False),
    ("linkedin", re.compile(r"^https://(?:www\.)?linkedin\.com/(?:posts|feed/update)/[\w:%.\-]+"), False),
    ("gmail", re.compile(r"^https://mail\.google\.com/mail/.*#(?:sent|inbox|all|search/[^/]+)/[\w]{10,}"), False),
    ("github", re.compile(r"^https://github\.com/[^/]+/[^/]+/(?:issues|pull)/\d+(?:#issuecomment-\d+)?$"), True),
    ("reddit", re.compile(r"^https://(?:www\.|old\.)?reddit\.com/r/\w+/comments/\w+"), False),
)


def check_message_post(spec, fetch=None):
    fetch = fetch or default_fetch
    link = str(spec.get("permalink") or spec.get("url") or "").strip()
    checks = [_c("permalink declared", link.startswith("https://"), _safe_url(link) or "no permalink in proof")]
    if not link.startswith("https://"):
        return _result("message_post", checks, spec)
    kind, public, m = "generic", True, None
    for name, rx, pub in PERMALINKS:
        mm = rx.match(link)
        if mm:
            kind, public, m = name, pub, mm
            break
    checks.append(_c("permalink shape", True, f"{kind} permalink"))
    if kind == "slack" and spec.get("ts"):
        want = f"{m.group(1)}.{m.group(2)}"
        checks.append(_c("slack ts matches", str(spec["ts"]).strip() == want, f"link ts {want} vs recorded {spec['ts']}"))
    if kind == "slack" and not spec.get("ts"):
        checks.append(_c("slack ts matches", False, "slack proof needs the message ts so the link can be matched"))
    if public:
        try:
            s, ct, b, _ = fetch(link)
            checks.append(_c("permalink reachable", 200 <= s < 400, f"HTTP {s}"))
        except Exception as e:  # noqa: BLE001
            checks.append(_c("permalink reachable", False, f"{type(e).__name__}: {e}"))
        if spec.get("marker"):
            try:
                s, ct, b, _ = fetch(link)
                checks.append(_c("post text present", str(spec["marker"]).lower() in b.decode("utf-8", "ignore").lower(), "marker check"))
            except Exception as e:  # noqa: BLE001
                checks.append(_c("post text present", False, str(e)))
    else:
        checks.append(_c("live reachability", True, f"skipped, {kind} needs a login; shape and id verified only"))
    return _result("message_post", checks, spec, {"permalink": _safe_url(link), "host_kind": kind, "live_checked": bool(public)})


# ------------------------------------------------------------------ file or doc
def _extract_text(path):
    ext = path.suffix.lower()
    if ext in (".md", ".txt", ".csv", ".tsv", ".json", ".jsonl", ".html", ".htm", ".yaml", ".yml", ".log", ".py", ".sh", ""):
        return path.read_text(errors="ignore"), ""
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
        return re.sub(r"<[^>]+>", " ", xml), ""
    if ext == ".pdf" and shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", str(path), "-"], capture_output=True, text=True, timeout=60)
        return r.stdout, ""
    return "", f"cannot extract text from {ext}"


def check_file_doc(spec, base=None):
    checks = []
    p = str(spec.get("path") or "").strip()
    sections = spec.get("sections") or spec.get("section") or []
    sections = [sections] if isinstance(sections, str) else list(sections)
    checks.append(_c("path declared", bool(p), p or "no path in proof"))
    checks.append(_c("expected section declared", bool(sections), "at least one expected section required" if not sections else f"{len(sections)} section(s)"))
    if not p:
        return _result("file_doc", checks, spec)
    path = Path(os.path.expanduser(p))
    if not path.is_absolute():
        path = Path(base or ".") / path
    try:
        exists = path.is_file()
        size = path.stat().st_size if exists else 0
    except OSError:
        exists, size = False, 0
    checks.append(_c("exists", exists, str(path.name) + ("" if exists else " not found")))
    min_bytes = int(spec.get("min_bytes") or 1)
    checks.append(_c("non-empty", size >= min_bytes, f"{size} bytes (min {min_bytes})"))
    if exists and size and sections:
        try:
            text, err = _extract_text(path)
        except Exception as e:  # noqa: BLE001
            text, err = "", f"{type(e).__name__}: {e}"
        if err:
            checks.append(_c("sections", False, err))
        else:
            low = text.lower()
            for s in sections[:20]:
                checks.append(_c("section present", str(s).lower() in low, f"{str(s)[:60]!r} " + ("found" if str(s).lower() in low else "NOT found")))
    return _result("file_doc", checks, spec, {"path": str(path), "bytes": size})


# ------------------------------------------------------------------ data migration
def count_rows(path, kind=None):
    path = Path(os.path.expanduser(str(path)))
    kind = (kind or path.suffix.lstrip(".")).lower()
    if kind in ("tsv", "csv"):
        import csv
        csv.field_size_limit(10 ** 8)
        with path.open(newline="", errors="ignore") as fh:
            return sum(1 for r in csv.reader(fh, delimiter="\t" if kind == "tsv" else ",") if any(x.strip() for x in r)) - 1
    if kind in ("jsonl", "ndjson"):
        return sum(1 for ln in path.read_text(errors="ignore").splitlines() if ln.strip())
    if kind == "json":
        data = json.loads(path.read_text())
        if isinstance(data, list):
            return len(data)
        if isinstance(data, dict):
            for k in ("issues", "items", "rows", "tickets", "data"):
                if isinstance(data.get(k), list):
                    return len(data[k])
        raise ValueError("json is not a list of rows")
    raise ValueError(f"unsupported file kind {kind!r}")


def check_data_migration(spec, base=None):
    checks = []

    def side(name):
        f = spec.get(f"{name}_file")
        if f:
            p = Path(os.path.expanduser(str(f)))
            if not p.is_absolute():
                p = Path(base or ".") / p
            try:
                return count_rows(p, spec.get(f"{name}_kind")), f"recounted from {p.name}"
            except Exception as e:  # noqa: BLE001
                checks.append(_c(f"{name} recount", False, f"{type(e).__name__}: {e}"))
                return None, ""
        v = spec.get(f"{name}_count")
        if isinstance(v, bool) or not isinstance(v, int):
            if v is not None and str(v).isdigit():
                return int(v), "self-reported"
            return None, ""
        return v, "self-reported"

    s, sn = side("source")
    d, dn = side("dest")
    checks.append(_c("source count", s is not None, f"{s} ({sn})" if s is not None else "no source_count or source_file"))
    checks.append(_c("dest count", d is not None, f"{d} ({dn})" if d is not None else "no dest_count or dest_file"))
    if s is not None and d is not None:
        checks.append(_c("counts match", s == d, f"source {s} vs destination {d}" + ("" if s == d else f" (diff {d - s:+d})")))
        if s == 0 and not spec.get("allow_empty"):
            checks.append(_c("non-zero", False, "0 rows migrated, nothing was proven"))
    if "self-reported" in (sn, dn):
        ev = spec.get("evidence_file")
        okf = False
        if ev:
            p = Path(os.path.expanduser(str(ev)))
            if not p.is_absolute():
                p = Path(base or ".") / p
            try:
                t = p.read_text(errors="ignore") if p.is_file() else ""
                okf = bool(t.strip()) and str(s) in t and str(d) in t
            except OSError:
                okf = False
        checks.append(_c("self-reported counts backed", okf,
                         "evidence_file non-empty and shows both counts" if okf else
                         "counts typed by hand need an evidence_file that contains both numbers (or use source_file and dest_file)"))
    return _result("data_migration", checks, spec, {"source_count": s, "dest_count": d})


# ------------------------------------------------------------------ unknown
def check_unknown(spec, base=None):
    proof = str(spec.get("proof") or "").strip()
    checks = []
    bare = proof.lower().strip(" .!") in PLACEHOLDER_PROOF
    specific = len(proof) >= 15 and bool(re.search(r"https?://|[\w./-]+\.\w{2,5}\b|\b[A-Z]{1,6}-\d+|\b\d{3,}\b|[/\\]", proof))
    checks.append(_c("explicit proof field", bool(proof) and not bare, "no proof field" if not proof else "bare assertion, not proof" if bare else f"{len(proof)} chars"))
    checks.append(_c("proof is specific", specific, "needs a URL, file path, id or count the reader can check" if not specific else "has a checkable reference"))
    for m in re.finditer(r"(?:(?<=\s)|^)(~?/[\w./~-]{3,})", proof):
        p = Path(os.path.expanduser(m.group(1)))
        if str(p).startswith(("/Users/", str(Path.home()))):
            ok = p.exists() and (p.is_dir() or p.stat().st_size > 0)
            checks.append(_c("referenced path", ok, f"{p.name} " + ("exists" if ok else "missing or empty")))
    return _result("unknown", checks, spec, {"proof_text": clean_reason(proof, 200)})


# ------------------------------------------------------------------ dispatch

def ticket_capability_name(d, spec=None):
    """Name of the capability a ticket is closing out, or ''."""
    if isinstance(spec, dict):
        n = str(spec.get("name") or spec.get("capability") or "").strip()
        if n:
            return n
    if not d:
        return ""
    d = Path(d)
    for fn in ("CAPABILITY", "capability"):
        p = d / fn
        if p.is_file():
            try:
                line = p.read_text(errors="ignore").strip().splitlines()[0].strip()
            except (OSError, IndexError):
                line = ""
            if line:
                return line
    for fn in ("TAGS", "TAG", "tags"):
        p = d / fn
        if p.is_file():
            try:
                raw = p.read_text(errors="ignore")
            except OSError:
                raw = ""
            m = re.search(r"(?i)capability\s*[:=]\s*([A-Za-z0-9][A-Za-z0-9._ -]{1,60})", raw)
            if m:
                return m.group(1).strip()
    for fn in ("TASK.md", "RESULT.md", "PROOF.json"):
        p = d / fn
        if p.is_file():
            try:
                raw = p.read_text(errors="ignore")
            except OSError:
                raw = ""
            m = re.search(r"(?i)(?:capability\s*(?:name)?|closeout)\s*[:=]\s*([A-Za-z0-9][A-Za-z0-9._ -]{1,60})", raw)
            if m:
                return m.group(1).strip()
    return ""


def ticket_is_capability(d):
    """True when the ticket is tagged capability."""
    if not d:
        return False
    d = Path(d)
    if ticket_capability_name(d):
        return True
    for fn in ("TAGS", "TAG", "tags", "CAPABILITY", "capability"):
        p = d / fn
        if p.is_file():
            try:
                raw = p.read_text(errors="ignore").lower()
            except OSError:
                raw = ""
            if fn.lower() == "capability" or "capability" in raw:
                return True
    for fn in ("TASK.md", "RESULT.md"):
        p = d / fn
        if p.is_file():
            try:
                raw = p.read_text(errors="ignore")
            except OSError:
                raw = ""
            if re.search(r"(?i)(^|\b)(tags?|label)s?\s*:\s*.*\bcapability\b", raw) or re.search(r"(?i)\[capability\]", raw):
                return True
    slug = re.sub(r"^T-\d+-?", "", d.name).lower()
    return bool(re.search(r"(^|-)capability(-|$)", slug))


def check_capability(spec, base=None, queue=None):
    """Proof type for a capability closeout: tools/check_capability_closeout.py must PASS."""
    name = ticket_capability_name(base, spec)
    checks = [_c("capability named", bool(name), name or "PROOF.json type=capability needs name (for example PostGrid)")]
    if not name:
        return _result("capability", checks, spec)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import check_capability_closeout as ccc
        res = ccc.check(name, queue=queue or QUEUE)
    except Exception as exc:  # noqa: BLE001 - the proof gate must never crash the dispatcher
        checks.append(_c("closeout check ran", False, "check_capability_closeout error %s: %s" % (type(exc).__name__, exc)))
        return _result("capability", checks, spec, {"capability": name})
    ok = res.get("status") == "PASS"
    detail = "PASS" if ok else ("missing: " + "; ".join(res.get("missing") or []))
    checks.append(_c("closeout " + res.get("status", "?"), ok, detail))
    return _result("capability", checks, spec, {"capability": name, "closeout": res})


def check_spec(spec, base=None, fetch=None, gh=None, email_lookup=None):
    spec = dict(spec or {})
    t = canonical_type(spec.get("type")) or "unknown"
    if t == "deploy":
        return check_deploy(spec, fetch)
    if t == "code_pr":
        return check_code_pr(spec, gh)
    if t == "booking":
        return check_booking(spec, email_lookup, base)
    if t == "message_post":
        return check_message_post(spec, fetch)
    if t == "file_doc":
        return check_file_doc(spec, base)
    if t == "data_migration":
        return check_data_migration(spec, base)
    if t == "capability":
        return check_capability(spec, base)
    return check_unknown(spec, base)


def _load_spec(d):
    d = Path(d)
    p = d / "PROOF.json"
    if p.is_file():
        try:
            data = json.loads(p.read_text())
            if isinstance(data, list):
                return data
            return data if isinstance(data, dict) else None
        except ValueError:
            return {"type": "unknown", "proof": "", "_error": "PROOF.json is not valid JSON"}
    # explicit proof field in RESULT.md: "PROOF: ..." (unknown types only)
    try:
        for line in (d / "RESULT.md").read_text(errors="ignore").splitlines():
            m = re.match(r"^\s*PROOF:\s*(.+)$", line)
            if m:
                return {"type": "unknown", "proof": m.group(1).strip()}
    except OSError:
        pass
    return None


def infer_type(d):
    """Work type from the folder when PROOF.json does not declare one. '' means no recognised type."""
    d = Path(d)
    if ticket_is_capability(d):
        return "capability"
    try:
        import verify_gate
        wt = verify_gate.work_type(d)
    except Exception:  # noqa: BLE001
        wt = "generic"
    if wt == "pr":
        return "code_pr"
    if wt in ("application", "outreach", "distribution", "hunt", "tests"):
        return "covered"  # verify_gate already demands receipts, listings, rows or a test run for these
    slug = re.sub(r"^T-\d+-?", "", d.name).lower()
    if re.search(r"(^|-)(deploy|redeploy|vercel-deploy|release-ship|ship-prod)(-|$)", slug):
        return "deploy"
    if re.search(r"(^|-)(migrate|migration|import-all|backfill)(-|$)", slug):
        return "data_migration"
    if re.search(r"(^|-)(book|booking|reserve|appointment|reservation)(-|$)", slug):
        return "booking"
    return ""


def _pr_urls(d):
    urls = []
    d = Path(d)
    try:
        text = (d / "RESULT.md").read_text(errors="ignore")
        urls += [f"https://github.com/{o}/{r}/pull/{n}" for o, r, n in PR_URL.findall(text)]
    except OSError:
        pass
    try:
        for line in (d / "pr.tsv").read_text(errors="ignore").splitlines()[1:]:
            urls += [f"https://github.com/{o}/{r}/pull/{n}" for o, r, n in PR_URL.findall(line)]
    except OSError:
        pass
    return list(dict.fromkeys(urls))


def check_ticket(d, queue=None, fetch=None, gh=None, email_lookup=None, write=True):
    """Run the gate on a ticket folder. Returns the evidence dict (also written to PROOF_EVIDENCE.json).
    supplied=False means no proof was declared at all (distinct from a failed smoke test)."""
    d = Path(d)
    spec = _load_spec(d)
    declared = canonical_type((spec or {}).get("type")) if isinstance(spec, dict) else ""
    inferred = "" if declared else infer_type(d)
    out = None
    if isinstance(spec, list):
        parts = [check_spec(s, base=str(d), fetch=fetch, gh=gh, email_lookup=email_lookup) for s in spec]
        checks = [c for r in parts for c in r["checks"]]
        out = _result("multi", checks, spec, {"parts": [r["type"] for r in parts]})
        out["supplied"] = True
    elif spec and "_error" in spec:
        out = _result("unknown", [_c("PROOF.json", False, spec["_error"])], spec)
        out["supplied"] = True
    elif spec:
        out = check_spec(spec, base=str(d), fetch=fetch, gh=gh, email_lookup=email_lookup)
        out["supplied"] = True
    elif inferred == "covered":
        out = {"type": "covered", "ok": True, "supplied": True, "checked_at": _now(), "reason": "", "spec_sha1": "",
               "checks": [_c("covered by verify_gate", True, "work type has its own receipt rules in tools/verify_gate.py")]}
    elif inferred == "code_pr":
        urls = _pr_urls(d)
        out = check_code_pr({"prs": urls, "ignore_closed": True}, gh) if urls else _result("code_pr", [_c("pr declared", False, "no PR URL in RESULT.md or pr.tsv")])
        out["supplied"] = bool(urls)
    elif inferred in ("deploy", "booking", "data_migration", "capability"):
        if inferred == "capability":
            out = _result("capability", [_c("proof declared", False, "capability ticket has no PROOF.json; write {\"type\":\"capability\",\"name\":\"<NAME>\"}")])
        else:
            out = _result(inferred, [_c("proof declared", False, f"{inferred} ticket has no PROOF.json; write one so the output is smoke tested")])
        out["supplied"] = False
    else:
        out = _result("unknown", [_c("explicit proof field", False, "no PROOF.json and no 'PROOF:' line in RESULT.md")])
        out["supplied"] = False
    out["ticket"] = d.name
    out["evidence_line"] = evidence_line(out)
    if write:
        try:
            (d / "PROOF_EVIDENCE.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
        except OSError:
            pass
    return out


def evidence_line(r):
    bits = [r.get("type", "?"), "PASS" if r.get("ok") else "FAIL"]
    if r.get("url"):
        bits.append(f"{r['url']} HTTP {r.get('http_status')} assets {r.get('assets_ok')}")
    if r.get("prs"):
        bits.append(", ".join(f"{p['pr']} {p['state']} {p['checks']} checks" for p in r["prs"]))
    if r.get("permalink"):
        bits.append(r["permalink"])
    if r.get("confirmation_id"):
        bits.append("confirmation " + r["confirmation_id"])
    if r.get("path"):
        bits.append(Path(r["path"]).name + f" {r.get('bytes')} bytes")
    if r.get("dest_count") is not None:
        bits.append(f"rows {r.get('source_count')}/{r.get('dest_count')}")
    if not r.get("ok") and r.get("reason"):
        bits.append("reason: " + r["reason"])
    return clean_reason("proof " + " ".join(str(b) for b in bits), 400)


def dispatch_gate(d, verdict, queue=None, fetch=None, gh=None, email_lookup=None):
    """Called by dispatch_pass after verify_gate. Only a PASS needs proof. Returns
    {verdict, proof_failed, enforced, evidence, reason, no_retry}. Never raises."""
    base = {"verdict": verdict, "proof_failed": False, "enforced": False, "evidence": None, "reason": "", "no_retry": False}
    if str(verdict).upper() != "PASS":
        return base
    try:
        cfg = mode_config(queue)
        ev = check_ticket(d, queue, fetch=fetch, gh=gh, email_lookup=email_lookup)
        base["evidence"] = ev
        if ev["ok"]:
            return base
        unknown_ticket = ev.get("type") == "unknown" and not ev.get("supplied")
        mode = cfg["unknown"] if unknown_ticket else cfg["mode"]
        base["reason"] = ev["reason"]
        base["enforced"] = mode == "enforce"
        if mode == "enforce":
            base["verdict"], base["proof_failed"] = "FAIL", True
            # A booking or message with no proof may still have happened; a retry could duplicate it.
            base["no_retry"] = ev.get("type") in ("booking", "message_post")
        return base
    except Exception as e:  # noqa: BLE001 - the gate must never take the dispatcher down
        base["reason"] = f"proof gate error {type(e).__name__}: {e}"
        return base


def apply_failure(d, reason):
    """A failed proof turns the ticket's result into STATUS: FAILED so every downstream reader (attempts.py
    RUN_FAILED, self_recovery.scan_failed, capacity checks) sees the same truth. The agent's own claim is
    kept in RESULT.agent-claimed.md and below the new header. Nothing is deleted."""
    d = Path(d)
    res = d / "RESULT.md"
    try:
        original = res.read_text(errors="replace") if res.is_file() else ""
    except OSError:
        return False
    if not original:
        return False
    claimed = d / "RESULT.agent-claimed.md"
    try:
        if not claimed.exists():
            claimed.write_text(original)
        header = ("STATUS: FAILED\n"
                  f"PROOF GATE FAILED: {clean_reason(reason, 400)}\n"
                  "The task ran and claimed success, but the type-specific smoke test did not pass "
                  "(rules/PROOF_OF_WORK_RULE.md). Evidence: PROOF_EVIDENCE.json. The agent's original result follows.\n\n"
                  "--- agent-claimed result ---\n")
        body = original if not original.startswith("STATUS: FAILED\nPROOF GATE FAILED") else original
        tmp = d / ".RESULT.proof.tmp"
        tmp.write_text(header + body)
        tmp.replace(res)
        return True
    except OSError:
        return False


def delegation_id(d):
    d = Path(d)
    try:
        t = (d / "DELEGATION_ID").read_text().strip().split()[0]
        if re.fullmatch(r"D-\d{4,}", t):
            return t
    except (OSError, IndexError):
        pass
    spec = _load_spec(d)
    if isinstance(spec, dict) and re.fullmatch(r"D-\d{4,}", str(spec.get("delegation_id") or "")):
        return spec["delegation_id"]
    return ""


def update_delegation_row(d, passed, reason, queue=None, timeout=90):
    """Record the gate result on the ticket's delegation log row, only through tools/delegation_log.py."""
    did = delegation_id(d)
    if not did:
        return ""
    q = Path(queue or QUEUE)
    tool = HERE / "delegation_log.py"
    if passed:
        cmd = [sys.executable, str(tool), "--queue", str(q), "update", did, "--outcome", "success",
               "--proof-dir", str(d), "--no-notify"]
    else:
        ev = ""
        try:
            ev = json.loads((Path(d) / "PROOF_EVIDENCE.json").read_text()).get("evidence_line", "")
        except (OSError, ValueError):
            pass
        cmd = [sys.executable, str(tool), "--queue", str(q), "update", did, "--outcome", "failed",
               "--failure-reason", "proof gate: " + clean_reason(reason, 250),
               "--learned", "A finished run is not proof; the smoke test failed so the ticket went to RUN_FAILED",
               "--evidence", ev or "proof gate failed, see PROOF_EVIDENCE.json in the ticket folder", "--no-notify"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return did if r.returncode in (0, 1) else f"{did} (log write rc={r.returncode}: {(r.stderr or '')[:120]})"
    except (OSError, subprocess.SubprocessError) as e:
        return f"{did} (log write error {type(e).__name__})"


# ------------------------------------------------------------------ delegation log helpers
def type_for_task_type(task_type):
    t = str(task_type or "").strip().lower()
    return TASK_TYPE_MAP.get(t) or canonical_type(t) or "unknown"


def ticket_dir_in(text):
    """First existing ticket folder (has RESULT.md) named in free text, e.g. the --evidence a reconciler passes."""
    for m in re.finditer(r"(?:(?<=[\s:;,|(])|^)(~?/[^\s|;,()]+)", str(text or "")):
        p = Path(os.path.expanduser(m.group(1).rstrip(".")))
        try:
            if p.is_dir() and (p / "RESULT.md").is_file():
                return p
        except OSError:
            continue
    return None


def gate_for_log(task_type, spec=None, proof_dir=None, proof_text=None, queue=None, fetch=None, gh=None,
                 email_lookup=None, evidence_hint=""):
    """Used by delegation_log.py update --outcome success. Returns evidence dict with supplied flag.
    With no explicit proof, a ticket folder named in the evidence (tools/work_feeder.py passes one) is gated."""
    if not (proof_dir or spec or proof_text):
        hinted = ticket_dir_in(evidence_hint)
        if hinted:
            proof_dir = hinted
    if proof_dir:
        return check_ticket(proof_dir, queue, fetch=fetch, gh=gh, email_lookup=email_lookup)
    if spec:
        s = dict(spec) if isinstance(spec, dict) else json.loads(spec)
        s.setdefault("type", type_for_task_type(task_type))
        r = check_spec(s, base=os.getcwd(), fetch=fetch, gh=gh, email_lookup=email_lookup)
        r["supplied"] = True
        r["evidence_line"] = evidence_line(r)
        return r
    t = type_for_task_type(task_type)
    if proof_text and t == "unknown":
        r = check_unknown({"proof": proof_text})
        r["supplied"] = True
        r["evidence_line"] = evidence_line(r)
        return r
    r = _result(t, [_c("proof supplied", False, ("explicit --proof text" if t == "unknown" else f"a {t} proof via --proof-spec or --proof-dir") + " is required for success")])
    r["supplied"] = False
    r["evidence_line"] = evidence_line(r)
    return r


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="proof_of_work.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("dir", nargs="?")
    c.add_argument("--spec")
    c.add_argument("--no-write", action="store_true")
    sub.add_parser("mode")
    sub.add_parser("selftest")
    a = ap.parse_args(argv)
    if a.cmd == "mode":
        print(json.dumps(mode_config()))
        return 0
    if a.cmd == "selftest":
        return subprocess.call([sys.executable, str(QUEUE / "tests" / "test_proof_of_work.py")])
    if a.spec:
        r = check_spec(json.loads(a.spec), base=os.getcwd())
        r["supplied"] = True
        r["evidence_line"] = evidence_line(r)
    elif a.dir:
        r = check_ticket(a.dir, write=not a.no_write)
    else:
        ap.error("give a ticket dir or --spec")
    print(json.dumps(r, indent=2, default=str))
    if not r.get("supplied", True):
        return 2
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
