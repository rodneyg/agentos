#!/usr/bin/env python3
"""Deterministic outreach copy from real axe findings (Codex-free, no Dots, no model). Rodney Nov 23 7:51 AM ET: no waiting.

draft(company, domain, to, home) -> dict | None. Uses only facts in the T-10155 scan JSON: rule, page type, visible text, measured ratio and colors.
Returns None when no finding can be stated plainly and accurately (the caller then falls back to the writer request).
Wording follows tools/outreach_example_email.txt exactly; the close is business_footer.close()."""
from __future__ import annotations
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import business_footer

OFFER = ("Those changes are the scope of this offer. I can apply them in a duplicate Shopify theme and leave you dated before-and-after checks "
         "for $1,500, paid only after you confirm the issues are gone.\n\nIf this is useful, reply and I will send the exact pages and the proposed theme changes.")


def page_kind(url: str) -> str:
    path = re.sub(r"^https?://[^/]+", "", url or "").split("?")[0].rstrip("/")
    if not path:
        return "homepage"
    if path.startswith("/products/"):
        return "product page"
    if path.startswith("/collections"):
        return "collection page"
    if path.startswith("/cart"):
        return "cart page"
    if path.startswith("/pages/"):
        return "page " + path.split("/", 2)[2].replace("-", " ")[:30]
    return ""


def text_of(html: str) -> str:
    t = re.sub(r"<[^>]+>", " ", html or "")
    t = re.sub(r"\b(Regular price|Sale price|Unit price|Skip to content)\b", " ", t)
    t = re.sub(r"&amp;", "&", t)
    return re.sub(r"\s+", " ", t).strip()


def scans(domain: str, home: Path):
    for p in home.glob(f"T-10155-ada-shopify-docket-remediation-test/evidence/scans/*{domain}*.json"):
        try:
            yield json.loads(p.read_text())
        except ValueError:
            continue


def findings(domain: str, home: Path) -> list[dict]:
    out = []
    for d in scans(domain, home):
        for pg in d.get("results", []):
            kind = page_kind(pg.get("url", ""))
            for v in pg.get("violations", []):
                for n in v.get("nodes", [])[:3]:
                    out.append({"rule": v["id"], "impact": v.get("impact"), "kind": kind, "html": n.get("html", ""), "failure": n.get("failure") or ""})
    return out


def contrast_fact(f):
    m = re.search(r"contrast of ([\d.]+) \(foreground color: (#\w+), background color: (#\w+)", f["failure"])
    txt = text_of(f["html"])
    if not m or not f["kind"] or not (2 <= len(txt) <= 40):
        return None
    ratio = float(m.group(1))
    if ratio >= 4.5:
        return None
    return (ratio, f"On the {f['kind']}, the text \"{txt}\" is {m.group(2)} on {m.group(3)}, a contrast ratio of {m.group(1)} to 1, below the 4.5 to 1 minimum.",
            "Text contrast")


def name_fact(f):
    if f["rule"] not in ("button-name", "link-name") or not f["kind"]:
        return None
    what = "button" if f["rule"] == "button-name" else "link"
    return (9.0, f"On the {f['kind']}, a {what} has no text or label for screen readers, so they announce it only as \"{what}\".",
            "Unlabeled " + what)


def zoom_fact(f):
    if f["rule"] != "meta-viewport" or "maximum-scale" not in f["html"] + f["failure"]:
        return None
    return (8.0, "The theme's viewport tag sets maximum-scale=1.0, which blocks pinch zoom on phones for people who need larger text.", "Mobile zoom blocked")


def draft(company: str, domain: str, to: str, home: Path, task: str = "") -> dict | None:
    cands, seen = [], set()
    for f in findings(domain, home):
        for fn in (contrast_fact, name_fact, zoom_fact):
            r = fn(f)
            if r and r[1] not in seen:
                seen.add(r[1]); cands.append(r)
    if not cands:
        return None
    # prefer the worst contrast (lowest ratio), then names, then zoom; distinct kinds only, at most two
    cands.sort(key=lambda r: (0 if r[2] == "Text contrast" else 1, r[0] if r[2] == "Text contrast" else -r[0]))
    pick, kinds = [], set()
    for r in cands:
        if r[2] in kinds:
            continue
        pick.append(r); kinds.add(r[2])
        if len(pick) == 2:
            break
    found = "Shopify theme issues" if len(pick) > 1 else "a Shopify theme issue"
    # Rodney's standing rule: subjects use "Topic - Name" (plain hyphen). Nov 24 2026.
    subj = pick[0][2] + (" and " + pick[1][2].lower() if len(pick) > 1 else "") + f" - {company}"
    body = (f"Hi {company} team,\n\nI did a short WCAG review of {domain} and found {found}. " + " ".join(r[1] for r in pick)
            + f"\n\n{OFFER}\n\nExample Owner Jr.\n\n{business_footer.close()}")
    try:
        import holiday_greeting as _hg
        body = _hg.apply(body, subject=subj[:90], task=task, mode="cold")
    except Exception:  # noqa: BLE001
        pass
    return {"to": to, "subject": subj[:90], "body": body, "company": company, "task": task, "written_by": "draft_from_scan"}


if __name__ == "__main__":
    d = draft(sys.argv[1], sys.argv[2], sys.argv[3], Path.home())
    print(json.dumps(d, indent=1) if d else "no usable finding")
