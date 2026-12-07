#!/usr/bin/env python3
"""Resume tailoring gate (Rodney, Dec 5 2026 8:42 AM ET; rules/RESUME_TAILORING_RULE.md).

Every application goes out with a resume tailored to that exact role. This module is the single source for:
  * generate  a role-specific resume from candidate/base.txt (reorder and emphasize real facts only),
  * check     a resume file before any submit: missing, identical to base (normalized text, not file hash),
              invented content, wrong dates or title, side-business mentions, location or address,
  * ensure    generate-if-needed then check, record in state/tailored-resumes.tsv, queue NEEDS_TAILOR on failure,
  * spotcheck daily diff report of 3 of the day's submissions (state/tailoring-spotcheck-YYYYMMDD.md).

Never invents experience, dates or titles. Years: React/TypeScript 6, AI systems 4, AWS 8, Go 3, C#/.NET 8, 13 total.
FormerCo stays "Staff Software Engineer, Nov 2025 - Present" (LinkedIn, candidate/employment-history.json).
No em dashes. No LLC, side business or side project. No street address or location line.

CLI (exit 0 ok, 6 NEEDS_TAILOR, 2 usage):
  resume_tailor_gate.py check --resume PATH [--json]
  resume_tailor_gate.py ensure --company C --role R [--url U] [--jd-file F] [--lane L] [--task T] [--need-link] [--json]
  resume_tailor_gate.py spotcheck [--date YYYYMMDD] [--n 3]
  resume_tailor_gate.py links [--max N]
  resume_tailor_gate.py pending [--agent instinct|dots]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import hashlib
import html as htmllib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from collections import Counter
from pathlib import Path

NEEDS_TAILOR_RC = 6
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

# Real years only (Rodney, standing rule). Anything else in a summary is fabricated-looking.
YEARS = {"react": 6, "typescript": 6, "ai": 4, "aws": 8, "go": 3, "c#": 8, ".net": 8}
TOTAL_YEARS = 13
EXTRA_SKILLS = {"go", "c#", ".net", "react"}  # true per the years above; may be added to Skills when the role names them
NUMW = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                                    "eleven", "twelve", "thirteen", "fourteen", "fifteen"])}
DATE_RE = re.compile(r"^[A-Z][a-z]{2} \d{4} - (?:[A-Z][a-z]{2} \d{4}|Present)$")
FORBIDDEN_RE = re.compile(r"\bLLC\b|side project|side compan|side business|moonlight|example business|tech group|Person-54", re.I)
LOCATION_RE = re.compile(r"(?i:los angeles|detroit|\bcalifornia\b)|\b00001\b|,\s*CA\b|"
                         r"\b\d{1,5}\s+[A-Z][a-z]+\s+(?:st|street|ave|avenue|blvd|boulevard|road|rd|drive|dr|lane|ln)\b")
SHARED_DIR_RE = re.compile(r"^(overnight-|jobs-overnight-base|jobs-variants|base-)")


def root() -> Path:
    return Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))


def now_et() -> str:
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- text helpers
def norm(text: str) -> str:
    t = (text or "")
    for ch in "\u2012\u2013\u2014\u2015":
        t = t.replace(ch, "-")
    t = re.sub(r"(?m)^\s*[-*\u2022]\s+", "", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def read_text(path: Path) -> str:
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        exe = shutil.which("pdftotext") or "/opt/homebrew/bin/pdftotext"
        p = subprocess.run([exe, "-layout", str(path), "-"], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            raise OSError(f"pdftotext failed: {p.stderr.strip()[:120]}")
        return p.stdout
    return path.read_text(encoding="utf-8", errors="replace")


def sha(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")


def role_slug(company: str, role: str) -> str:
    return (slug(company) + "-" + slug(role))[:100].strip("-")


def pdf_name(company: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", company or "")
    return "Rodney_Owner_Jr_Resume_" + ("".join(w if w[:1].isupper() else w.capitalize() for w in words) or "Role") + ".pdf"


# ---------------------------------------------------------------- parse / render markdown resume
def parse(md: str) -> dict:
    out = {"header": [], "summary": "", "jobs": [], "skills": [], "other": []}
    sec = None
    cur = None
    summ = []
    for raw in (md or "").splitlines():
        l = raw.strip()
        if not l:
            continue
        u = l.upper()
        if u == "SUMMARY":
            sec = "summary"
            continue
        if u in ("PROFESSIONAL EXPERIENCE", "EXPERIENCE"):
            sec = "exp"
            continue
        if u == "SKILLS":
            sec = "skills"
            continue
        if sec is None:
            out["header"].append(l)
        elif sec == "summary":
            summ.append(l)
        elif sec == "exp":
            if l.startswith("- "):
                if cur is None:
                    out["other"].append(l)
                else:
                    cur["bullets"].append(l[2:].strip())
            elif DATE_RE.match(l):
                if cur is not None:
                    cur["dates"] = l
            else:
                cur = {"head": l, "dates": "", "bullets": []}
                out["jobs"].append(cur)
        elif sec == "skills":
            m = re.match(r"^([^:]+):\s*(.+)$", l)
            if m:
                out["skills"].append((m.group(1).strip(), [t.strip() for t in m.group(2).split(",") if t.strip()]))
            else:
                out["other"].append(l)
    out["summary"] = " ".join(summ)
    return out


def render_md(p: dict) -> str:
    lines = list(p["header"]) + ["", "SUMMARY", p["summary"], "", "PROFESSIONAL EXPERIENCE"]
    for j in p["jobs"]:
        lines.append(j["head"])
        if j["dates"]:
            lines.append(j["dates"])
        lines.extend("- " + b for b in j["bullets"])
        lines.append("")
    lines.append("SKILLS")
    lines.extend(f"{lab}: {', '.join(toks)}" for lab, toks in p["skills"])
    return "\n".join(lines).rstrip() + "\n"


def render_html(p: dict) -> str:
    e = htmllib.escape
    css = ("@page{size:Letter;margin:0.5in}body{font-family:Helvetica,Arial,sans-serif;font-size:9.6pt;line-height:1.28;margin:0;color:#111}"
           "h1{font-size:17pt;margin:0}h2{font-size:10pt;border-bottom:1px solid #333;margin:9px 0 3px;padding-bottom:1px}"
           ".c{font-size:9pt;margin-bottom:2px}.r{font-weight:bold;margin-top:5px}.d{font-style:italic}"
           "ul{margin:1px 0 0 16px;padding:0}li{margin:0}")
    h = p["header"]
    body = [f"<h1>{e(h[0])}</h1>" if h else ""]
    if len(h) > 1:
        body.append('<div class="c">' + "<br>".join(e(x) for x in h[1:]) + "</div>")
    body.append(f"<h2>SUMMARY</h2><div>{e(p['summary'])}</div><h2>PROFESSIONAL EXPERIENCE</h2>")
    for j in p["jobs"]:
        body.append(f'<div class="r">{e(j["head"])}</div>')
        if j["dates"]:
            body.append(f'<div class="d">{e(j["dates"])}</div>')
        if j["bullets"]:
            body.append("<ul>" + "".join(f"<li>{e(b)}</li>" for b in j["bullets"]) + "</ul>")
    body.append("<h2>SKILLS</h2>")
    body.extend(f"<div>{e(lab)}: {e(', '.join(toks))}</div>" for lab, toks in p["skills"])
    return f"<html><head><meta charset='utf-8'><style>{css}</style></head><body>{''.join(body)}</body></html>"


# ---------------------------------------------------------------- base resume
def base_path() -> Path:
    return root() / "candidate" / "base.txt"


def base_parsed() -> dict:
    return parse(read_text(base_path()))


def base_texts() -> dict:
    """Every file that counts as 'the base resume' for the identical check."""
    r = root()
    files = [base_path(), r / "candidate" / "resume-verified-1116.pdf"]
    files += sorted((r / "resumes").glob("jobs-overnight-base-*/Rodney_Owner_Jr_Resume.pdf"))
    out = {}
    for f in files:
        if f.is_file():
            try:
                out[str(f)] = read_text(f)
            except OSError:
                pass
    return out


# ---------------------------------------------------------------- keyword model (true facts only)
GROUPS = {
    "frontend": {"re": r"\breact\b|typescript|javascript|front-?end|\bui\b|\bweb\b", "sentence":
                 "Six years building with React and TypeScript, from component architecture to production release.",
                 "tokens": ["React", "TypeScript", "JavaScript"]},
    "ai": {"re": r"\bai\b|\bllm|machine learning|agentic|\bagents?\b|genai|generative|artificial intelligence", "sentence":
           "Four years building AI systems, most recently production AI-agent reliability: failure classification, retry handling, and PHI-safe observability.",
           "tokens": []},
    "cloud": {"re": r"\baws\b|amazon web|docker|kubernetes|\bk8s\b|ci/cd|infrastructure|platform|devops|cloud|terraform", "sentence":
              "Eight years on AWS, with Docker, Kubernetes, and CI/CD in production.",
              "tokens": ["AWS", "Docker", "Kubernetes", "CI/CD", "Google Cloud Platform"]},
    "backend": {"re": r"back-?end|\bapis?\b|node\.?js|graphql|python|postgres|mysql|full-?stack|distributed|services", "sentence":
                "Backend and API work in Node.js and GraphQL, on PostgreSQL and MySQL.",
                "tokens": ["Node.js", "GraphQL", "Python", "PostgreSQL", "MySQL"]},
    "dotnet": {"re": r"c#|\.net|dotnet", "sentence": "Eight years with C# and .NET.", "tokens": ["C#", ".NET"]},
    "go": {"re": r"\bgolang\b|\bgo (?:language|services|backend|developer|engineer)|\(go\)|[,/]\s*go\b|\bgo\s*[,/]", "sentence":
           "Three years writing Go.", "tokens": ["Go"]},
    "mobile": {"re": r"\bios\b|android|swift|mobile|react native|kotlin", "sentence":
               "Shipped iOS, Android, and React Native apps to production, including apps for connected devices.",
               "tokens": ["Swift", "React Native", "Kotlin", "Objective-C", "Jetpack Compose"]},
    "security": {"re": r"security|threat|encrypt|phishing|privacy|compliance|identity|\bauth|\bsso\b|oauth", "sentence":
                 "Security background: threat-model reviews and a public-key-encrypted Chrome extension used by 100k+ people.",
                 "tokens": []},
    "reliability": {"re": r"reliab|observab|\bsre\b|incident|on-?call|monitoring|resilien|rollout", "sentence":
                    "Production reliability work: observability, safe rollouts, and failure handling.",
                    "tokens": []},
}
GROUP_ORDER = list(GROUPS)
KEYWORD_RES = {  # JD keyword -> skills token (only tokens that are true)
    "React": r"\breact\b(?! native)", "TypeScript": r"typescript", "JavaScript": r"javascript", "Node.js": r"node\.?js|\bnode\b",
    "GraphQL": r"graphql", "Python": r"\bpython\b", "AWS": r"\baws\b|amazon web", "Docker": r"docker", "Kubernetes": r"kubernetes|\bk8s\b",
    "PostgreSQL": r"postgres", "MySQL": r"mysql", "CI/CD": r"ci/cd|continuous (?:integration|delivery)", "Go": GROUPS["go"]["re"],
    "C#": r"c#", ".NET": r"\.net|dotnet", "Swift": r"\bswift\b", "React Native": r"react native", "Kotlin": r"kotlin",
}
BULLET_HINTS = {"frontend": r"extension|ui|react|rider-experience|apps", "ai": r"ai-agent|ai agent",
                "cloud": r"ci/cd|jenkins|deploy|release|build farm", "backend": r"latency|workflow|throughput|exception layer|search|analytics",
                "mobile": r"android|ios|swift|fordpass|scooter|ble", "security": r"encrypt|threat|phishing|vulnerab|phi|redaction",
                "reliability": r"retr|observab|rollback|failure|regress|reliab|crash|health|telemetry", "dotnet": r"$^", "go": r"$^"}


def jd_scores(title: str, jd: str) -> dict:
    t, j = (title or "").lower(), (jd or "").lower()
    s = {}
    for g, spec in GROUPS.items():
        rx = re.compile(spec["re"], re.I)
        s[g] = 3 * len(rx.findall(t)) + min(len(rx.findall(j)), 6)
    return s


def matched_tokens(title: str, jd: str) -> list:
    text = f"{title}\n{jd}".lower()
    return [tok for tok, rx in KEYWORD_RES.items() if re.search(rx, text, re.I)]


def tailor(base: dict, company: str, role: str, jd: str = "") -> dict:
    """Role-specific resume built only from base facts: new summary from true sentences, bullets reordered by relevance,
    Skills reordered with matched true keywords first. No bullet, date, title or employer is created or changed."""
    scores = jd_scores(role, jd)
    ranked = sorted((g for g in GROUP_ORDER if scores[g] > 0), key=lambda g: (-scores[g], GROUP_ORDER.index(g)))
    if not ranked:
        ranked = ["frontend", "backend"]
    chosen = ranked[:2]
    hits = matched_tokens(role, jd)
    parts = ["Staff software engineer and former founder with 13 years building production software."]
    parts += [GROUPS[g]["sentence"] for g in chosen]
    shown = [t for t in hits if t not in ("Go", "C#", ".NET")][:4]
    if shown:
        parts.append("Hands-on with " + (", ".join(shown[:-1]) + ", and " + shown[-1] if len(shown) > 1 else shown[0]) + ".")
    parts.append("End-to-end ownership from architecture to release.")
    out = {"header": list(base["header"]), "summary": " ".join(parts), "jobs": [], "skills": [], "other": []}
    for j in base["jobs"]:
        def score(b, _g=ranked):
            return sum(scores[g] for g in scores if re.search(BULLET_HINTS.get(g, "$^"), b, re.I) and g in _g[:3])
        bl = sorted(j["bullets"], key=lambda b: -score(b))  # stable: ties keep base order
        out["jobs"].append({"head": j["head"], "dates": j["dates"], "bullets": bl})
    hit_set = {h.casefold() for h in hits}
    for lab, toks in base["skills"]:
        toks = list(toks)
        for extra in ("Go", "C#"):
            if lab.lower().startswith("languages") and extra.casefold() in hit_set and extra.casefold() not in {t.casefold() for t in toks}:
                toks.append(extra)
        for extra in ("React", ".NET"):
            if lab.lower().startswith("platforms") and extra.casefold() in hit_set and extra.casefold() not in {t.casefold() for t in toks}:
                toks.append(extra)
        toks.sort(key=lambda t: 0 if t.casefold() in hit_set else 1)
        out["skills"].append((lab, toks))

    def line_score(item):
        lab, toks = item
        return -sum(1 for t in toks if t.casefold() in hit_set) - (3 if lab.lower().startswith("ai") and scores["ai"] > 0 else 0)
    out["skills"].sort(key=line_score)
    return out


# ---------------------------------------------------------------- validation
def _num(s: str):
    s = s.lower().rstrip("+")
    return int(s) if s.isdigit() else NUMW.get(s)


def years_findings(summary: str) -> list:
    out = []
    rx = re.compile(r"\b(\d{1,2}\+?|" + "|".join(NUMW) + r")\b(?:\s+years?)?(?:\s+(?:of|with|on|in|building|writing|using))*\s+([A-Za-z#.]+)", re.I)
    for m in rx.finditer(summary or ""):
        n = _num(m.group(1))
        has_years = bool(re.match(r"\s+years?", summary[m.end(1):m.end(1) + 8], re.I))
        tech = m.group(2).lower().strip(".,;:")
        if tech in YEARS:
            if n != YEARS[tech]:
                out.append(("invented_years", f"{m.group(0)!r}: real years for {tech} are {YEARS[tech]}"))
        elif has_years and n != TOTAL_YEARS:
            out.append(("invented_years", f"{m.group(0)!r}: only the 13 year total is a real generic figure"))
    return out


def lint_findings(text: str) -> list:
    out = []
    try:
        import resume_lint as rl
        for f in rl.lint(text):
            out.append(("lint", str(f)[:160]))
        for f in rl.employment_findings(text):
            out.append(("employment", str(f)[:160]))
    except Exception as exc:  # noqa: BLE001  fail closed: a broken linter must not pass a resume
        out.append(("lint_error", f"{type(exc).__name__}: {exc}"))
    return out


def validate(md: str, base: dict) -> list:
    """Findings (code, message). Empty list means every fact traces to the base resume."""
    f = []
    p = parse(md)
    for ch in ("\u2012", "\u2013", "\u2014", "\u2015"):
        if ch in md:
            f.append(("em_dash", "em or en dash present"))
            break
    if FORBIDDEN_RE.search(md):
        f.append(("forbidden_mention", "LLC, side business or side project text: " + FORBIDDEN_RE.search(md).group(0)))
    if LOCATION_RE.search(md):
        f.append(("location_or_address", "location or street address text: " + LOCATION_RE.search(md).group(0)))
    if p["header"] != base["header"]:
        f.append(("header_changed", "contact header differs from candidate/base.txt"))
    if [(j["head"], j["dates"]) for j in p["jobs"]] != [(j["head"], j["dates"]) for j in base["jobs"]]:
        f.append(("jobs_changed", "employer, title or dates differ from the verified resume"))
    else:
        for pj, bj in zip(p["jobs"], base["jobs"]):
            if Counter(map(norm, pj["bullets"])) != Counter(map(norm, bj["bullets"])):
                f.append(("invented_or_dropped_bullet", f"bullets differ from base under {bj['head']}"))
    blue = next((j for j in p["jobs"] if "| FormerCo" in j["head"]), None)
    if not blue or blue["head"] != "STAFF SOFTWARE ENGINEER | FormerCo":
        f.append(("formerco", "FormerCo title line is not 'STAFF SOFTWARE ENGINEER | FormerCo'"))
    elif blue["dates"] != "Nov 2025 - Present":
        f.append(("formerco", "FormerCo dates are not 'Nov 2025 - Present'"))
    f += years_findings(p["summary"])
    allowed = {t.casefold() for _, toks in base["skills"] for t in toks} | EXTRA_SKILLS
    for _, toks in p["skills"]:
        for t in toks:
            if t.casefold() not in allowed:
                f.append(("unknown_skill", f"skill not on the verified resume: {t}"))
    base_labels = sorted(l for l, _ in base["skills"])
    if sorted(l for l, _ in p["skills"]) != base_labels:
        f.append(("skills_sections_changed", "Skills section labels differ from base"))
    if p["other"]:
        f.append(("unparsed_content", "content outside summary, experience bullets and skills: " + "; ".join(p["other"])[:120]))
    if not p["summary"].strip():
        f.append(("no_summary", "empty summary"))
    f += lint_findings(md)
    return f


def delta(p: dict, base: dict) -> dict:
    d = {"summary_changed": norm(p["summary"]) != norm(base["summary"]), "bullets_reordered": 0, "skills_changed": False}
    for pj, bj in zip(p["jobs"], base["jobs"]):
        if list(map(norm, pj["bullets"])) != list(map(norm, bj["bullets"])):
            d["bullets_reordered"] += 1
    d["skills_changed"] = [(l, [t.casefold() for t in toks]) for l, toks in p["skills"]] != [(l, [t.casefold() for t in toks]) for l, toks in base["skills"]]
    d["identical"] = not (d["summary_changed"] or d["bullets_reordered"] or d["skills_changed"])
    d["shallow"] = d["summary_changed"] and not d["bullets_reordered"] and not d["skills_changed"]
    return d


# ---------------------------------------------------------------- check a resume file
def check_resume(path, *, role_ctx: str = "") -> dict:
    """Gate check for one resume file. ok False means NEEDS_TAILOR; reasons name every failed rule."""
    res = {"ok": False, "status": "NEEDS_TAILOR", "reasons": [], "path": str(path or ""), "md": "", "pdf": "", "delta": {}, "legacy": False}
    r = res["reasons"]
    if not path:
        r.append("missing: no resume path given")
        return res
    p = Path(str(path)).expanduser()
    if p.is_dir():
        pdfs = sorted(p.glob("*.pdf"))
        p = pdfs[0] if pdfs else p / "resume.md"
    if not p.is_file():
        r.append(f"missing: {p.name} does not exist")
        return res
    try:
        res["path"] = str(p.resolve())
    except OSError:
        pass
    rr = root()
    try:
        rel = p.resolve().relative_to((rr / "resumes").resolve())
        parent_name = rel.parts[0]
    except (ValueError, OSError):
        rel, parent_name = None, ""
    if rel is None:
        r.append("not_in_resumes: tailored resumes live under resumes/<role-slug>/, base files do not count")
    if SHARED_DIR_RE.match(parent_name or ""):
        r.append(f"shared_variant: {parent_name} is shared across roles, not role-specific")
    md_path = p if p.suffix.lower() in (".md", ".txt") else p.parent / "resume.md"
    pdf_path = p if p.suffix.lower() == ".pdf" else next(iter(sorted(p.parent.glob("*.pdf"))), None)
    if not md_path.is_file():
        r.append("no_source_md: resume.md next to the PDF is required so the content can be verified")
        return res
    res["md"] = str(md_path)
    if pdf_path is not None:
        res["pdf"] = str(pdf_path)
    try:
        md = read_text(md_path)
        base = base_parsed()
    except OSError as exc:
        r.append(f"unreadable: {exc}")
        return res
    if not md.strip():
        r.append("missing: resume.md is empty")
        return res
    texts = base_texts()
    key = norm(md)
    for name, t in texts.items():
        if key == norm(t):
            r.append(f"identical_to_base: normalized text equals {Path(name).name}")
            break
    pm = parse(md)
    res["delta"] = delta(pm, base)
    if res["delta"]["identical"] and not any(x.startswith("identical_to_base") for x in r):
        r.append("identical_to_base: summary, bullet order and skills all match candidate/base.txt")
    for code, msg in validate(md, base):
        r.append(f"{code}: {msg}")
    if pdf_path is None or not Path(pdf_path).is_file():
        r.append("no_pdf: tailored PDF is missing")
    else:
        try:
            ptxt = read_text(Path(pdf_path))
            for t in texts.values():
                if norm(ptxt) == norm(t):
                    r.append("pdf_identical_to_base: the PDF text equals a base resume")
                    break
            a, b = Counter(norm(ptxt).split()), Counter(key.split())
            overlap = sum((a & b).values()) / max(1, sum(b.values()))
            if overlap < 0.97:
                r.append(f"pdf_md_mismatch: PDF text matches resume.md only {overlap:.0%}")
            for ch in ("\u2013", "\u2014", "\u2015"):
                if ch in ptxt:
                    r.append("em_dash: dash character in the PDF")
                    break
            if FORBIDDEN_RE.search(ptxt) or LOCATION_RE.search(ptxt):
                r.append("pdf_forbidden_text: side business, location or address text in the PDF")
        except (OSError, subprocess.SubprocessError) as exc:
            r.append(f"pdf_unreadable: {exc}")
    if not (md_path.parent / "tailor.json").is_file():
        res["legacy"] = True  # made before the gate; accepted only if every check above passes
    res["ok"] = not r
    res["status"] = "OK" if res["ok"] else "NEEDS_TAILOR"
    return res


# ---------------------------------------------------------------- JD fetch (public ATS APIs only, cached)
def fetch_jd(url: str, timeout: int = 10) -> str:
    if os.environ.get("AQ_TEST_NO_NETWORK") == "1" or not url:
        return ""
    r = root()
    cache = r / "state" / "jd-cache" / (hashlib.sha1(url.encode()).hexdigest()[:16] + ".txt")
    if cache.is_file():
        return cache.read_text(errors="replace")
    api = None
    m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)", url)
    if m:
        api = ("gh", f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}", None)
    m = re.search(r"jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", url)
    if m:
        api = ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}", m.group(2))
    m = re.search(r"jobs(?:\.eu)?\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
    if m:
        api = ("lever", f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}", None)
    if not api:
        return ""
    try:
        req = urllib.request.Request(api[1], headers={"User-Agent": "Mozilla/5.0 resume-tailor/1.0"})
        data = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace"))
        if api[0] == "gh":
            text = htmllib.unescape(data.get("content", ""))
        elif api[0] == "ashby":
            text = next((j.get("descriptionPlain", "") for j in data.get("jobs", []) if j.get("id") == api[2]), "")
        else:
            text = data.get("descriptionPlain", "")
        text = re.sub(r"<[^>]+>", " ", text)
    except Exception:  # noqa: BLE001  network is best-effort; title-only tailoring still passes the gate
        return ""
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(text)
    except OSError:
        pass
    return text


# ---------------------------------------------------------------- PDF render (headless Chrome, one low-priority process)
def chrome_bin() -> str:
    for c in (root() / "profiles/bin/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
              Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")):
        if c.is_file():
            return str(c)
    return ""


def render_pdf(p: dict, out: Path) -> bool:
    chrome = chrome_bin()
    if not chrome:
        return False
    with tempfile.TemporaryDirectory(prefix="resume-pdf-") as td:
        h = Path(td) / "resume.html"
        h.write_text(render_html(p), encoding="utf-8")
        cmd = ["/usr/bin/nice", "-n", "15", chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
               f"--user-data-dir={td}/profile", "--no-first-run", f"--print-to-pdf={out}", f"file://{h}"]
        try:
            subprocess.run(cmd, capture_output=True, timeout=90)
        except (subprocess.SubprocessError, OSError):
            return False
    return Path(out).is_file() and Path(out).stat().st_size > 1000


# ---------------------------------------------------------------- ledger and NEEDS_TAILOR queue
LEDGER_COLS = ["time_et", "lane", "task", "company", "role", "url", "status", "resume_pdf", "pdf_sha256", "resume_md_sha256",
               "delta", "reason"]
NEEDS_COLS = ["time_et", "agent", "company", "role", "url", "reason", "status"]


def _append(path: Path, cols: list, row: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", newline="", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        if not fh.read(1):
            csv.writer(fh, delimiter="\t", lineterminator="\n").writerow(cols)
        fh.seek(0, 2)
        csv.writer(fh, delimiter="\t", lineterminator="\n").writerow([str(x).replace("\t", " ").replace("\n", " ") for x in row])


def read_tsv(path: Path) -> list:
    try:
        with Path(path).open(encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh, delimiter="\t"))
    except OSError:
        return []
    if not rows:
        return []
    head = rows[0]
    return [dict(zip(head, r)) for r in rows[1:] if r]


def ledger_path() -> Path:
    return root() / "state" / "tailored-resumes.tsv"


def needs_path() -> Path:
    return root() / "state" / "needs-tailor.tsv"


def record(lane, task, company, role, url, res: dict) -> None:
    d = res.get("delta") or {}
    dsum = "identical" if d.get("identical") else f"summary={int(bool(d.get('summary_changed')))} bullets_jobs={d.get('bullets_reordered', 0)} skills={int(bool(d.get('skills_changed')))}"
    pdf = res.get("pdf") or ""
    _append(ledger_path(), LEDGER_COLS, [now_et(), lane, task, company, role, url, res.get("status"), pdf, sha(Path(pdf)) if pdf else "",
                                         sha(Path(res["md"])) if res.get("md") else "", dsum, "; ".join(res.get("reasons") or [])[:400]])


def _role_key(company, role, url) -> str:
    return (url or "").strip().lower() or (slug(company) + "|" + slug(role))


def queue_needs_tailor(agent, company, role, url, reason) -> bool:
    """Blocked roles go back to the queue, never dropped. One pending row per role."""
    key = _role_key(company, role, url)
    for r in read_tsv(needs_path()):
        if r.get("status") == "pending" and _role_key(r.get("company"), r.get("role"), r.get("url")) == key:
            return False
    _append(needs_path(), NEEDS_COLS, [now_et(), agent, company, role, url, reason[:300], "pending"])
    return True


def pending_needs_tailor(agent=None, limit=50) -> list:
    out, seen = [], set()
    for r in read_tsv(needs_path()):
        if r.get("status") != "pending" or (agent and r.get("agent") not in (agent, "")):
            continue
        k = _role_key(r.get("company"), r.get("role"), r.get("url"))
        if k in seen:
            continue
        seen.add(k)
        out.append({"company": r["company"], "role": r["role"], "url": r["url"], "needs_tailor_reason": r.get("reason", "")})
    return out[:limit]


def close_needs_tailor(company, role, url, status="done") -> None:
    p = needs_path()
    rows = read_tsv(p)
    if not rows:
        return
    key = _role_key(company, role, url)
    with p.open("w", newline="", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(NEEDS_COLS)
        for r in rows:
            if r.get("status") == "pending" and _role_key(r.get("company"), r.get("role"), r.get("url")) == key:
                r["status"] = status
            w.writerow([r.get(c, "") for c in NEEDS_COLS])


# ---------------------------------------------------------------- Drive links (Instinct and Dots cannot read Mini files)
def drive_name(pdf: Path) -> str:
    try:
        import google_outbox as go
        return go.resume_drive_name(str(pdf))
    except Exception:  # noqa: BLE001
        return Path(pdf).name


def drive_link(pdf: Path) -> str:
    try:
        import google_outbox as go
        return go.resume_link_cache(root()).get(str(pdf), "")
    except Exception:  # noqa: BLE001
        return ""


def queue_link(pdf: Path, url: str) -> None:
    try:
        import google_outbox as go
        pending = (root() / go.RESUME_PENDING_REL)
        if pending.is_file() and str(pdf) in pending.read_text():
            return
        go.queue_resume_upload(root(), url or str(pdf), "Resume", str(pdf))
    except Exception:  # noqa: BLE001
        pass


def resolve_links(max_files: int = 4, uploader=None) -> int:
    """Upload queued tailored resumes to the user's private Drive via the existing outbox uploader."""
    import google_outbox as go
    return go.resolve_resume_links(root(), uploader=uploader, max_files=max_files)


# ---------------------------------------------------------------- ensure: the pre-submit gate
def find_existing(company: str, role: str):
    d = root() / "resumes" / role_slug(company, role)
    return d if d.is_dir() else None


def ensure(company, role, url="", *, jd_text=None, lane="", task="", need_link=False, render=True, fetch=True, agent="") -> dict:
    """Return {ok, status, pdf, md, link, name, reasons}. Generates the role resume when missing or invalid,
    verifies it against the base, records it, and queues NEEDS_TAILOR on failure. Never submits anything."""
    res = {"ok": False, "status": "NEEDS_TAILOR", "pdf": "", "md": "", "link": "", "name": "", "reasons": []}
    try:
        slug_dir = root() / "resumes" / role_slug(company, role)
        chk = None
        if slug_dir.is_dir():
            chk = check_resume(slug_dir)
        if chk is None or not chk["ok"]:
            n, target = 0, slug_dir
            while target.exists() and (n < 9):
                n += 1
                target = Path(f"{slug_dir}-{dt.date.today():%Y%m%d}" + ("" if n == 1 else f"-{n}"))
            if target.exists():
                res["reasons"] = ["no free resume folder name"]
                raise RuntimeError("no folder")
            jd = jd_text if jd_text is not None else (fetch_jd(url) if fetch else "")
            base = base_parsed()
            tp = tailor(base, company, role, jd)
            target.mkdir(parents=True)
            (target / "resume.md").write_text(render_md(tp), encoding="utf-8")
            pdf = target / pdf_name(company)
            ok_pdf = render_pdf(tp, pdf) if render else False
            (target / "tailor.json").write_text(json.dumps({
                "company": company, "role": role, "url": url, "created": now_et(), "base": str(base_path()),
                "base_sha256": sha(base_path()), "jd_chars": len(jd or ""), "keywords": matched_tokens(role, jd or ""),
                "pdf_rendered": bool(ok_pdf), "generator": "tools/resume_tailor_gate.py", "task": task, "lane": lane}, indent=1) + "\n")
            chk = check_resume(target)
            if (chk["ok"] is False) and not ok_pdf and "no_pdf" not in " ".join(chk["reasons"]):
                chk["reasons"].append("no_pdf: PDF render failed")
        res.update(ok=chk["ok"], status=chk["status"], pdf=chk.get("pdf", ""), md=chk.get("md", ""), reasons=list(chk["reasons"]), delta=chk.get("delta", {}))
        if res["ok"] and res["pdf"]:
            res["name"] = drive_name(Path(res["pdf"]))
            if need_link:
                res["link"] = drive_link(Path(res["pdf"]))
                if not res["link"]:
                    queue_link(Path(res["pdf"]), url)
        record(lane, task, company, role, url, {**chk, "status": "OK" if res["ok"] else "NEEDS_TAILOR"})
    except Exception as exc:  # noqa: BLE001  fail closed
        res["ok"] = False
        res["status"] = "NEEDS_TAILOR"
        res["reasons"] = res["reasons"] or [f"gate_error: {type(exc).__name__}: {exc}"]
    if not res["ok"]:
        queue_needs_tailor(agent or lane or "", company, role, url, "; ".join(res["reasons"]))
    else:
        try:
            close_needs_tailor(company, role, url, "done")  # 20261206: a verified resume clears the pending NEEDS_TAILOR row
        except Exception:  # noqa: BLE001
            pass
    return res


def finish_link(res: dict, company, role, url) -> dict:
    """After resolve_links: a role bound for Instinct or Dots needs a Drive link as well as a verified file."""
    if res.get("ok") and not res.get("link") and res.get("pdf"):
        res["link"] = drive_link(Path(res["pdf"]))
        if not res["link"]:
            res["ok"] = False
            res["status"] = "NEEDS_TAILOR"
            res["reasons"] = list(res.get("reasons") or []) + ["awaiting_drive_link: tailored resume is verified but not yet uploaded to Drive"]
            queue_needs_tailor("", company, role, url, "awaiting_drive_link")
    return res


def gate_roles(roles, *, lane="", task="", agent="", need_link=False, ensure_fn=None):
    """One pre-submit gate for a list of role dicts (company, role, url). Returns (ok_roles, blocked_roles).
    ok roles carry resume_pdf, resume_name and resume_link (Drive link when need_link). Blocked roles are queued as
    NEEDS_TAILOR by ensure and returned with needs_tailor_reason. Never raises, fails closed. 20261206."""
    fn = ensure_fn or (lambda r: ensure(r.get("company", ""), r.get("role", ""), r.get("url", ""), lane=lane, task=task,
                                        need_link=need_link, agent=agent or lane))
    ok, blocked = [], []
    for r in roles:
        try:
            res = fn(r)
            if need_link and ensure_fn is None:
                res = finish_link(res, r.get("company", ""), r.get("role", ""), r.get("url", ""))
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "reasons": [f"gate_error: {type(exc).__name__}: {exc}"]}
        if res.get("ok") and res.get("pdf"):
            ok.append({**r, "resume_pdf": res["pdf"], "resume_name": res.get("name") or Path(res["pdf"]).name,
                       "resume_link": res.get("link", "")})
        else:
            blocked.append({**r, "needs_tailor_reason": "; ".join(res.get("reasons") or ["unknown"])[:300]})
    return ok, blocked


# ---------------------------------------------------------------- daily spot-check
def _sent_rows_for(day: dt.date) -> list:
    out = []
    try:
        with (root() / "handoffs" / "sent.tsv").open(encoding="utf-8", newline="") as fh:
            for r in csv.reader(fh, delimiter="\t"):
                if len(r) < 7 or not r[0].startswith(day.isoformat()):
                    continue
                if not r[6].strip().lower().startswith("sent") or r[3].startswith("alt:"):
                    continue
                out.append({"time": r[0], "task": r[1], "lane": r[2], "company": r[3], "role": r[4], "url": r[5]})
    except OSError:
        pass
    return out


def _ledger_for(url, company, role) -> dict | None:
    key = _role_key(company, role, url)
    best = None
    for r in read_tsv(ledger_path()):
        if r.get("status") == "OK" and (_role_key(r.get("company"), r.get("role"), r.get("url")) == key
                                        or (url and url.lower() == (r.get("url") or "").lower())):
            best = r
    return best


def spotcheck(day: dt.date | None = None, n: int = 3, out_dir: Path | None = None) -> dict:
    day = day or dt.date.today()
    subs = _sent_rows_for(day)
    for back in (1, 2):  # 20261206: "3 recent submissions": top up from the previous two days when today is thin
        if len({_role_key(x["company"], x["role"], x["url"]) for x in subs}) >= n:
            break
        subs = subs + _sent_rows_for(day - dt.timedelta(days=back))
    seen, uniq = set(), []
    for s in subs:
        k = _role_key(s["company"], s["role"], s["url"])
        if k not in seen:
            seen.add(k)
            uniq.append(s)
    base = base_parsed()
    recs = {id(s): _ledger_for(s["url"], s["company"], s["role"]) for s in uniq}
    covered = sum(1 for s in uniq if recs[id(s)])
    pick = random.Random(day.isoformat()).sample(uniq, min(n, len(uniq)))
    rows, verdicts = [], []
    for s in pick:
        rec = recs[id(s)]
        v = {"submission": s, "verdict": "", "details": []}
        if not rec:
            v["verdict"] = "NO_TAILOR_RECORD"
            v["details"].append("no state/tailored-resumes.tsv row for this role; nothing proves a tailored resume was uploaded "
                                "(submitted before the gate, or by a lane that bypassed it)")
        else:
            md = Path(rec["resume_pdf"]).parent / "resume.md" if rec.get("resume_pdf") else None
            if not md or not md.is_file():
                v["verdict"] = "MISSING_FILE"
                v["details"].append(f"recorded resume is gone: {rec.get('resume_pdf')}")
            else:
                text = md.read_text(encoding="utf-8")
                d = delta(parse(text), base)
                findings = validate(text, base)
                bad = [f for f in findings if f[0] in ("invented_or_dropped_bullet", "invented_years", "unknown_skill", "jobs_changed",
                                                      "header_changed", "forbidden_mention", "location_or_address", "formerco", "unparsed_content")]
                if d["identical"] or sha(Path(rec["resume_pdf"])) != rec.get("pdf_sha256"):
                    v["verdict"] = "IDENTICAL" if d["identical"] else "CHANGED_AFTER_SUBMIT"
                elif bad:
                    v["verdict"] = "FABRICATED_LOOKING"
                    v["details"] += [f"{c}: {m}" for c, m in bad]
                elif d["shallow"]:
                    v["verdict"] = "SHALLOW"
                    v["details"].append("only the summary changed; bullets and skills match base order")
                else:
                    v["verdict"] = "TAILORED"
                v["diff"] = _diff_text(base, parse(text))
                v["resume"] = rec.get("resume_pdf")
        verdicts.append(v)
    # repeat detection: same lane failing in the previous 7 days
    repeats = []
    for i in range(1, 8):
        f = (out_dir or root() / "state") / f"tailoring-spotcheck-{(day - dt.timedelta(days=i)):%Y%m%d}.md"
        if f.is_file():
            txt = f.read_text()
            for v in verdicts:
                if v["verdict"] in ("NO_TAILOR_RECORD", "IDENTICAL", "FABRICATED_LOOKING", "MISSING_FILE") and \
                        re.search(rf"VERDICT: (NO_TAILOR_RECORD|IDENTICAL|FABRICATED_LOOKING|MISSING_FILE) lane={re.escape(v['submission']['lane'])}\b", txt):
                    repeats.append(f"{v['submission']['lane']} (also {f.name})")
    lines = [f"# Tailoring spot-check {day.isoformat()}", "",
             f"Generated {now_et()} ET. Rule: rules/RESUME_TAILORING_RULE.md.", "",
             f"Submissions logged in handoffs/sent.tsv for the day: {len(uniq)}. With a tailored-resume record: {covered}. Without: {len(uniq) - covered}.",
             f"Picked {len(pick)} (seeded by date).", ""]
    for v in verdicts:
        s = v["submission"]
        lines += [f"## {s['company']} | {s['role']}", f"VERDICT: {v['verdict']} lane={s['lane']}", f"- task {s['task']} sent {s['time']}", f"- url {s['url']}"]
        if v.get("resume"):
            lines.append(f"- resume {v['resume']}")
        lines += [f"- {d}" for d in v["details"]]
        if v.get("diff"):
            lines += ["", "Base vs tailored:", "```", v["diff"], "```"]
        lines.append("")
    if not pick:
        lines.append("No submissions today, nothing to check.")
    if repeats:
        lines += ["## REPEAT MISS", "Needs a deeper fix, not a patch: " + ", ".join(sorted(set(repeats))), ""]
    if any(v["verdict"] in ("NO_TAILOR_RECORD", "IDENTICAL", "FABRICATED_LOOKING", "MISSING_FILE", "CHANGED_AFTER_SUBMIT") for v in verdicts):
        lines.append("OVERALL: FLAGGED")
    else:
        lines.append("OVERALL: PASS" if pick else "OVERALL: NO_DATA")
    path = (out_dir or root() / "state") / f"tailoring-spotcheck-{day:%Y%m%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).replace("\u2014", "-").replace("\u2013", "-") + "\n", encoding="utf-8")
    return {"path": str(path), "picked": len(pick), "total": len(uniq), "covered": covered, "verdicts": [v["verdict"] for v in verdicts], "repeats": repeats}


def _diff_text(base: dict, p: dict) -> str:
    out = ["SUMMARY base: " + base["summary"], "SUMMARY role: " + p["summary"]]
    for bj, pj in zip(base["jobs"], p["jobs"]):
        bo, po = list(map(norm, bj["bullets"])), list(map(norm, pj["bullets"]))
        if bo != po:
            first = pj["bullets"][0] if pj["bullets"] else ""
            out.append(f"BULLETS reordered under {bj['head']}: now leads with: {first[:90]}")
    bs = {l: t for l, t in base["skills"]}
    for lab, toks in p["skills"]:
        if toks != bs.get(lab):
            out.append(f"SKILLS {lab}: {', '.join(toks)}")
    added = [t for _, toks in p["skills"] for t in toks if t.casefold() not in {x.casefold() for _, ts in base["skills"] for x in ts}]
    if added:
        out.append("SKILL TOKENS added (true per years list): " + ", ".join(added))
    return "\n".join(out)


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("--resume", required=True); c.add_argument("--json", action="store_true")
    e = sub.add_parser("ensure")
    for a in ("--company", "--role"):
        e.add_argument(a, required=True)
    for a in ("--url", "--jd-file", "--lane", "--task", "--agent"):
        e.add_argument(a, default="")
    e.add_argument("--need-link", action="store_true"); e.add_argument("--no-pdf", action="store_true"); e.add_argument("--json", action="store_true")
    s = sub.add_parser("spotcheck"); s.add_argument("--date"); s.add_argument("--n", type=int, default=3)
    k = sub.add_parser("links"); k.add_argument("--max", type=int, default=4)
    q = sub.add_parser("pending"); q.add_argument("--agent")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        r = check_resume(a.resume)
        if a.json:
            print(json.dumps(r, indent=1))
        else:
            print(("OK " if r["ok"] else "NEEDS_TAILOR ") + r["path"] + ("" if r["ok"] else " :: " + " | ".join(r["reasons"])))
        return 0 if r["ok"] else NEEDS_TAILOR_RC
    if a.cmd == "ensure":
        jd = Path(a.jd_file).read_text() if a.jd_file else None
        r = ensure(a.company, a.role, a.url, jd_text=jd, lane=a.lane, task=a.task, need_link=a.need_link, render=not a.no_pdf, agent=a.agent)
        if a.json:
            print(json.dumps(r, indent=1))
        else:
            print(r["pdf"] if r["ok"] else "NEEDS_TAILOR :: " + " | ".join(r["reasons"]))
        return 0 if r["ok"] else NEEDS_TAILOR_RC
    if a.cmd == "spotcheck":
        day = dt.datetime.strptime(a.date, "%Y%m%d").date() if a.date else dt.date.today()
        out = spotcheck(day, a.n)
        print(json.dumps(out, indent=1))
        try:  # events.log line for Mini Ops and Jobs; verdict words only, no resume content, no contact details
            flagged = any(v != "TAILORED" for v in out["verdicts"])
            with (root() / "events.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{now_et()} ET\tresume_tailor_gate\ttailoring-spotcheck\t{'FLAGGED' if flagged else ('PASS' if out['picked'] else 'NO_DATA')} "
                         f"picked={out['picked']} of={out['total']} with_record={out['covered']} verdicts={','.join(out['verdicts'])} "
                         f"repeats={len(out['repeats'])} file={Path(out['path']).name}\n")
        except OSError:
            pass
        return 0
    if a.cmd == "links":
        print(resolve_links(a.max))
        return 0
    if a.cmd == "pending":
        print(json.dumps(pending_needs_tailor(a.agent), indent=1))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
