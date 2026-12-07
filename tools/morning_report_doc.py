#!/usr/bin/env python3
"""Zero-AI morning report as a Google Doc (Mini Ops, overnight directive Nov 27 2026). No Grok, no Codex.

  morning_report_doc.py [--test] [--no-doc] [--no-deliver] [--now "YYYY-MM-DD HH:MM"]

Reads only local ledgers (dispatch/outcomes.tsv, dispatch/launched.tsv, dispatch/codex-launches.tsv,
funnels/opportunity-ledger.tsv, funnels/inputs/checkout-sessions.json, needs-rodney.tsv, ready/, state/*),
builds 11 sections, each compared with the previous 24 hours, and keeps VERIFIED results (a PASS verdict from
VERIFY.sh, or a Stripe paid status) visibly apart from attempts, queued work and promises.
Writes reports/morning-report-doc-YYYYMMDD[-TEST].md, then creates a Google Doc through tools/gdoc_create.mjs
(signed-in agent-parallel profile, code only, HTML so headings, tables, bullets and bold numbers render).
Writes reports/morning-report-latest-url.txt with a timestamp line.
If the Doc cannot be created the URL file points at the local Markdown report and says why (FALLBACK).
Layout (Dec 6 2026): title with the date, a 3-line Bottom line, then Results, Needs you, Health, and Details.
"""
from __future__ import annotations
import argparse, csv, datetime as dt, json, os, re, subprocess, sys
from collections import Counter, defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

Q = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
ET = ZoneInfo("America/New_York")
REPORTS = Q / "reports"
URL_FILE = REPORTS / "morning-report-latest-url.txt"
csv.field_size_limit(10_000_000)

GOALS = [  # first match wins; order matters
    ("Applications and jobs", r"apply|ats-|job|recruit|interview|resume|hiring"),
    # t2012u: outreach work named with money words (econ-wave1-verify-contactable-leads, austin teaming
    # drafts, network-expand, hold-or-fix-outreach-links) was being counted as Money/System, which
    # understated outreach allocation. Unambiguous outreach terms now win before Money.
    ("Relationships and outreach", r"outreach|teaming|network-expand|contactable|follow-?up|handoff|relationship|warm-intro|intro-|docomomo|bamboo|linkedin-repl"),
    ("Money and consulting", r"econ|consult|cash|5k|offer|stripe|lead|buyer|demand|invoice|pricing|sales"),
    ("Relationships and outreach", r"handoff|relationship|follow-?up|outreach|meet|intro|linkedin|reply|docomomo|bamboo"),
    ("Products", r"pr-|merge|vouch|phantom|safedose|screenhawk|templetoss|buildhybrid|product|site|makerworld|dwyw|app|repo"),
    ("System and reliability", r"."),
]


def clean(s: str) -> str:
    return str(s).replace("\u2014", "-").replace("\u2013", "-")


def parse_ts(s: str):
    s = (s or "").strip().replace(" ET", "")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            d = dt.datetime.fromisoformat(s) if fmt is None else dt.datetime.strptime(s, fmt)
            return d if d.tzinfo else d.replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def tsv(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.reader(fh, delimiter="\t"))
    except OSError:
        return []


def goal_of(name: str) -> str:
    low = name.lower()
    for g, rx in GOALS:
        if re.search(rx, low):
            return g
    return GOALS[-1][0]


def short(name: str) -> str:
    m = re.match(r"T-\d+-(.*)", name)
    return (m.group(1) if m else name)[:80]


def first_link(folder: Path) -> str:
    for f in (folder / "RESULT.md",):
        try:
            t = f.read_text(errors="ignore")[:20000]
        except OSError:
            continue
        m = re.search(r"https://[^\s)\"'>\]]+", t)
        if m:
            return m.group(0)
    return str(folder / "RESULT.md")


def _align_ts(d, ref=None):
    """Make d comparable to ref. Naive values inherit ref's zone, or ET."""
    if d is None:
        return None
    if d.tzinfo is not None:
        if ref is not None and getattr(ref, "tzinfo", None) is not None:
            return d.astimezone(ref.tzinfo)
        return d
    if ref is not None and getattr(ref, "tzinfo", None) is not None:
        return d.replace(tzinfo=ref.tzinfo)
    return d.replace(tzinfo=ET)


class Window:
    def __init__(self, start, end):
        self.start, self.end = start, end

    def has(self, d):
        if d is None:
            return False
        start = _align_ts(self.start, d)
        end = _align_ts(self.end, d)
        d = _align_ts(d, start)
        return start <= d < end


def _bucket(status: str, verdict: str) -> str:
    """t2012u: one human-readable bucket per outcomes.tsv row, mirroring collect()'s precedence
    (PASS, then DEFERRED, then BLOCKED, else not-verified with its real reason)."""
    if verdict == "PASS":
        return "verified (PASS)"
    if verdict == "DEFERRED":
        return "deferred"
    if status == "BLOCKED" or verdict == "BLOCKED":
        return "blocked"
    return {"FAIL": "failed verification" if status == "SUCCESS" else "run failed",
            "PR_OPEN_UNVERIFIED": "PR open, awaiting verification",
            "EMPTY": "empty result", "TIMEOUT": "timed out", "YIELD": "yielded"}.get(
        verdict, f"other ({verdict or status or 'blank'})") if not (verdict == "FAIL" and status.startswith("MISSING")) \
        else "missing result or folder"


def collect(win: Window, names: dict) -> dict:
    out = {"verified": [], "failed": [], "deferred": 0, "blocked": [], "recovered": [], "attempts": 0,
           "verdicts": Counter()}  # t2012u: every finished row lands in exactly one bucket (sums to attempts)
    for r in tsv(Q / "dispatch" / "outcomes.tsv"):
        if len(r) < 7:
            continue
        fin = parse_ts(r[2])
        if not win.has(fin):
            continue
        key, verdict, status = r[0], r[6].strip().upper(), r[3].strip().upper()
        out["attempts"] += 1
        folder = names.get(key) or names.get(key.split(".")[0]) or ""
        rec = {"key": key, "base": key.split(".")[0], "folder": folder, "name": Path(folder).name if folder else key,
               "finished": fin}
        out["verdicts"][_bucket(status, verdict)] += 1
        if verdict == "PASS":
            out["verified"].append(rec)
            if re.search(r"\.a\d+(?=\.|$)", key):
                out["recovered"].append(rec)
        elif verdict == "DEFERRED":
            out["deferred"] += 1
        elif status == "BLOCKED" or verdict == "BLOCKED":
            out["blocked"].append(rec)
        else:
            out["failed"].append(rec)
    seen, uniq = set(), []
    for rec in out["verified"]:
        if rec["base"] in seen:
            continue
        seen.add(rec["base"]); uniq.append(rec)
    dup = len(out["verified"]) - len(uniq)
    if dup:  # a retried ticket that passed twice counts once as verified; show the extra rows, never drop them
        out["verdicts"]["verified (PASS)"] -= dup
        out["verdicts"]["repeat PASS of an already verified ticket"] += dup
    out["verified"] = uniq
    launches = [r for r in tsv(Q / "dispatch" / "codex-launches.tsv") if r and win.has(parse_ts(r[0]))]
    out["codex_launches"] = len(launches)
    opp = tsv(Q / "funnels" / "opportunity-ledger.tsv")
    hdr = opp[0] if opp else []
    new_opps, moved = Counter(), Counter()
    if hdr:
        ix = {h: i for i, h in enumerate(hdr)}
        for r in opp[1:]:
            try:
                first = parse_ts(r[ix["first_seen_et"]])
                last = dt.datetime.fromtimestamp(float(r[ix["last_seen_epoch"]] or 0), ET)
                state = r[ix["state"]]
            except (KeyError, IndexError, ValueError):
                continue
            if win.has(first):
                new_opps[state] += 1
            elif win.has(last):
                moved[state] += 1
    out["opps_new"], out["opps_moved"] = new_opps, moved
    return out


def provenance(folder: str) -> str:
    try:
        t = (Path(folder) / "PROVENANCE").read_text(errors="ignore")
    except OSError:
        return ""
    m = re.search(r"origin=(\S+)", t)
    return m.group(1) if m else ""


def apply_receipts(recs) -> list:
    rows = []
    for rec in recs:
        p = Path(rec["folder"]) / "apply.tsv"
        for r in tsv(p)[1:] if p.is_file() else []:
            rows.append((rec["name"], r))
    return rows



def _has_receipt(row: list | dict) -> bool:
    """True when an apply.tsv row is a submitted application with an ATS/Gmail receipt."""
    if isinstance(row, dict):
        vals = row
        status = str(vals.get("status") or vals.get("submitted") or "").strip().lower()
        proof = " ".join(str(vals.get(k) or "") for k in ("proof", "evidence", "receipt", "message_id"))
    else:
        # unknown column order: treat any submitted/applied token plus a 16+ hex id or mid= as a receipt
        blob = " ".join(str(c) for c in row)
        status = blob.lower()
        proof = blob
    if status and not any(s in status for s in ("submitted", "applied")):
        return False
    import re as _re
    return bool(_re.search(r"\b[0-9a-f]{16,}\b", proof, _re.I) or _re.search(r"message[_-]?id", proof, _re.I))


def _confirmed_receipt_files(root: Path) -> list:
    """Jobs-approved receipt lists. Unreviewed matcher output is never counted."""
    paths = []
    direct = root / "handoffs" / "apply-receipts-jobs-confirmed.tsv"
    if direct.is_file():
        paths.append(direct)
    handoffs = root / "handoffs"
    if handoffs.is_dir():
        for p in sorted(handoffs.glob("apply-receipts-jobs-confirmed-*.tsv")):
            if p.resolve() not in {x.resolve() for x in paths}:
                paths.append(p)
        for p in sorted(handoffs.glob("receipt-review-jobs-*.tsv")):
            paths.append(p)
    return paths


def load_jobs_confirmed_receipts(root: Path | None = None) -> list:
    """Load receipts Jobs has confirmed. Later approved files are included automatically."""
    root = root if root is not None else Q
    found, seen = [], set()
    for path in _confirmed_receipt_files(root):
        rows = tsv(path)
        if not rows:
            continue
        hdr = [h.strip() for h in rows[0]]
        has_verdict = "verdict" in [h.lower() for h in hdr]
        for r in rows[1:]:
            rec = {hdr[i]: r[i] if i < len(r) else "" for i in range(len(hdr))} if hdr else {}
            if has_verdict and (rec.get("verdict") or "").strip().lower() != "correct":
                continue
            mid = (rec.get("gmail_message_id") or rec.get("gmail_id") or rec.get("message_id") or rec.get("proof") or "").strip()
            rec.setdefault("message_id", mid)
            rec.setdefault("proof", mid)
            rec.setdefault("status", "submitted")
            key = mid or (rec.get("url") or "", rec.get("company") or "", rec.get("role") or "")
            if not mid or key in seen:
                continue
            seen.add(key)
            rec["_source_file"] = str(path)
            found.append(rec)
    return found


def receipt_backed_applications(win: Window | None = None) -> list:
    """Count only receipts Jobs has confirmed, not raw matcher or VERIFY.sh passes.

    Sources: handoffs/apply-receipts-jobs-confirmed.tsv, later jobs-confirmed-*.tsv
    files, and verdict=correct rows in handoffs/receipt-review-jobs-*.tsv.
    """
    found = []
    seen = set()
    for rec in load_jobs_confirmed_receipts(Q):
        key = rec.get("message_id") or rec.get("proof") or (rec.get("url") or "", rec.get("company") or "", rec.get("role") or "")
        if not key or key in seen:
            continue
        if win is not None:
            raw = rec.get("confirmed_at") or rec.get("recorded_at_et") or rec.get("confirmed_at_et") or ""
            ts = parse_ts(raw) if raw else None
            # A confirmed row with no date cannot be placed in a window; skip it
            # rather than count it in every report.
            if ts is None or not win.has(ts):
                continue
        seen.add(key)
        found.append(rec)
    # Also read the apply receipts ledger (Gmail confirmation emails), deduplicated
    # by message id and by company and role against everything already found.
    # Filter through the shared receipt classifier so security-code, verification,
    # rejection, and ATS-domain placeholder rows never enter the report.
    seen_cr = {((x.get("company") or "").strip().lower(), (x.get("role") or "").strip().lower()) for x in found}
    seen_ids = {x.get("message_id") for x in found if x.get("message_id")}
    try:
        import apply_receipt_reconcile as arr
        ledger_ok = arr.classified_ledger_receipts(Q)
    except Exception:
        ledger_ok = [r for r in load_apply_receipts_ledger(Q)]
    for rec in ledger_ok:
        mid = rec.get("message_id") or ""
        cr = ((rec.get("company") or "").strip().lower(), (rec.get("role") or "").strip().lower())
        # Dedup by message id always. Dedup by company+role only when the role is
        # known: two Walrus confirmations share a company and have no role on the
        # ledger, but they are different jobs (different Gmail ids).
        if mid and mid in seen_ids:
            continue
        if cr[1] and cr in seen_cr:
            continue
        if win is not None:
            ts = parse_ts(rec.get("confirmed_at") or "")
            if ts is None or not win.has(ts):
                continue
        seen_ids.add(mid)
        if cr[1]:
            seen_cr.add(cr)
        found.append(rec)
    return found


def load_apply_receipts_ledger(root: Path | None = None) -> list:
    """Rows of state/apply-receipts-ledger.tsv (confirmed_at, message_id, company, ...)."""
    root = root if root is not None else Q
    rows = tsv(root / "state" / "apply-receipts-ledger.tsv")
    if not rows:
        return []
    hdr = [h.strip() for h in rows[0]]
    out = []
    for r in rows[1:]:
        rec = {hdr[i]: (r[i] if i < len(r) else "") for i in range(len(hdr))}
        if not (rec.get("message_id") or "").strip() or not (rec.get("company") or "").strip():
            continue
        rec.setdefault("proof", rec["message_id"])
        rec.setdefault("status", "submitted")
        rec["_source_file"] = "state/apply-receipts-ledger.tsv"
        out.append(rec)
    return out


def money() -> dict:
    out = {"paid_all": None, "paid_real": None, "as_of": "", "source": "", "receipts_paid": None, "receipts_check": ""}
    try:
        s = json.loads((Q / "funnels" / "inputs" / "checkout-sessions.json").read_text())
        out.update(paid_all=s.get("paid_all"), paid_real=s.get("paid_possible_real"), as_of=s.get("as_of", ""),
                   source=s.get("source", ""))
        out["paid_sessions"] = [x for x in s.get("sessions", []) if str(x.get("payment_status", "")).lower() == "paid"]
    except (OSError, ValueError):
        out["paid_sessions"] = []
    try:
        r = json.loads((Q / "revenue" / "offer-receipts-1120" / "state.json").read_text())
        out["receipts_paid"], out["receipts_check"] = r.get("paid_total"), r.get("last_check_at", "")
    except (OSError, ValueError):
        pass
    return out


def needs_rodney() -> list:
    rows = tsv(Q / "needs-rodney.tsv")
    if not rows:
        return []
    hdr = rows[0]
    ix = {h: i for i, h in enumerate(hdr)}
    try:
        import needs_rodney_guard as _nrg
    except Exception:
        _nrg = None
    out = []
    for r in rows[1:]:
        st = r[ix.get("status", 5)] if len(r) > ix.get("status", 5) else ""
        if st.lower().startswith(("resolved", "closed", "done", "answered", "superseded", "dropped", "withdrawn")):
            continue
        question = r[ix.get("question", 3)] if len(r) > 3 else ""
        context = r[ix.get("task", 1)] if len(r) > 1 else ""
        if _nrg is not None:
            try:
                decision = _nrg.classify(question, context)
                if getattr(decision, "action", "") == "REJECT":
                    continue
            except Exception:
                pass
        out.append((r[ix.get("asked_at_et", 0)] if r else "", context, question))
    return out


def ready_summary(now) -> dict:
    by_value, upcoming, total = Counter(), [], 0
    try:
        entries = list((Q / "ready").iterdir())
    except OSError:
        entries = []
    for e in entries:
        if not e.is_dir() or not e.name.startswith("T-") or (e / "HOLD").exists():
            continue
        total += 1
        try:
            v = (e / "VALUE").read_text().strip() or "?"
        except OSError:
            v = "?"
        nb = None
        try:
            nb = parse_ts((e / "NOT_BEFORE").read_text().strip())
        except OSError:
            pass
        if nb and nb > now:
            if nb < now + dt.timedelta(hours=12):
                upcoming.append((nb, v, short(e.name)))
            continue
        by_value[v] += 1
    live = 0
    for sub in ("headless", "cloud", "claude", "gemini"):
        try:
            for p in (Q / sub).glob("*.pid"):
                try:
                    os.kill(int(p.read_text().strip()), 0); live += 1
                except (OSError, ValueError):
                    pass
        except OSError:
            pass
    return {"by_value": by_value, "upcoming": sorted(upcoming)[:8], "total": total, "live": live}


def capacity() -> dict:
    out = {}
    try:
        d = json.loads((Q / "state" / "claude-usage-latest.json").read_text()).get("parsed", {})
        out["claude_week"] = d.get("week_pct"); out["claude_reset"] = d.get("week_reset")
    except (OSError, ValueError):
        pass
    try:
        out["gemini"] = (Q / "GEMINI_QUOTA.txt").read_text().splitlines()[0]
    except (OSError, IndexError):
        out["gemini"] = "no quota hold"
    out["gemini_auth_expired"] = (Q / "state" / "AGY_AUTH_EXPIRED").exists()
    try:
        for line in (Q / "dispatch" / "capacity.state").read_text().splitlines():
            if line.startswith(("HEADLESS_CAP=", "HEADLESS_STATE=")):
                k, v = line.split("=", 1); out[k.lower()] = v
    except OSError:
        pass
    try:
        sys.path.insert(0, str(Q / "tools"))
        import disk_guard
        out["disk_free_gib"] = round(float(disk_guard.free_gib()), 1)
    except Exception:
        pass
    return out


PM_BOARD = "PM-994841232299592121514963"
COUNT_RX = re.compile(r"(?i)\b(before|recovered|restored|after|duplicates?|dupes?|kept|skipped|merged|appended)\b[^0-9\n]{0,24}?(\d[\d,]*)(?![\d:,.]*\d*\s*(?:UTC|ET|AM|PM)\b)(?![:\d])")


def continuity_section() -> list[str]:
    """Section 11: Board restore, sync and continuity proofs. Reads files only; marks each item PASS or FAIL."""
    L, verified, other = [], [], []
    proof = REPORTS / "continuity-proof-20261127.md"
    newer = sorted(REPORTS.glob("continuity-proof-*.md"))
    if proof.is_file():
        src = proof
    elif newer:
        src = newer[-1]
    else:
        src = None
    if src is None:
        other.append(f"FAIL Continuity proof: not produced ({proof} missing)")
    else:
        mt = dt.datetime.fromtimestamp(src.stat().st_mtime, ET)
        n = 0
        for line in src.read_text(errors="ignore").splitlines():
            t = line.strip().strip("|").strip()
            if not t or not re.search(r"\b(PASS|FAIL|PENDING|BLOCKED)\b", t, re.I):
                continue
            n += 1
            t = re.sub(r"\s*\|\s*", " | ", t)[:240]
            if re.search(r"\bPASS\b", t, re.I) and not re.search(r"\b(FAIL|PENDING|BLOCKED)\b", t, re.I):
                verified.append(f"PASS {t}")
            else:
                other.append(("FAIL " if not re.search(r"\bFAIL\b", t, re.I) else "") + t)
            if n >= 25:
                break
        if n == 0:
            other.append(f"FAIL Continuity proof file {src.name} ({mt:%b %d %I:%M %p} ET) has no PASS or FAIL lines")
        else:
            L.append(f"Source: {src} (modified {mt:%b %d %I:%M %p} ET)")
    # Board recovery post-mortem: last record for the id wins (postmortems.jsonl is append-update).
    rec = None
    try:
        for line in (Q / "state" / "postmortems.jsonl").read_text(errors="ignore").splitlines():
            if PM_BOARD in line:
                try:
                    r = json.loads(line)
                    if r.get("id") == PM_BOARD:
                        rec = r
                except ValueError:
                    pass
    except OSError:
        pass
    if rec is None:
        other.append(f"FAIL Board restore: post-mortem {PM_BOARD} not produced")
    else:
        blob = " ".join(str(rec.get(k) or "") for k in ("actual", "fix", "evidence", "attempts", "guard_test"))
        counts = []
        for k, v in COUNT_RX.findall(blob):
            item = f"{k.lower()} {v.rstrip(',')}"
            if item not in counts:
                counts.append(item)
        status = str(rec.get("status") or "open")
        dupes = [c for c in counts if c.startswith(("duplicate", "dupe"))]
        dupes_zero = all(c.split()[-1] == "0" for c in dupes) if dupes else False
        resolved = status.lower() in ("resolved", "fixed", "closed") and bool(rec.get("evidence"))
        line = (f"Board restore ({PM_BOARD}, status {status}): counts " + (", ".join(counts[:10]) or "none recorded")
                + (f"; evidence {str(rec.get('evidence'))[:160]}" if rec.get("evidence") else ""))
        if resolved and dupes_zero:
            verified.append("PASS " + line)
        else:
            why = []
            if not resolved:
                why.append("post-mortem not resolved with evidence")
            if not dupes_zero:
                why.append("no zero-duplicate count recorded")
            other.append("FAIL " + line + " (" + "; ".join(why) + ")")
    # board_id.py allocator ledger
    led = None
    try:
        sys.path.insert(0, str(Q / "tools"))
        import importlib
        bid = importlib.import_module("board_id")
        for name in ("LEDGER", "LEDGER_PATH", "LEDGER_FILE"):
            if hasattr(bid, name):
                led = Path(getattr(bid, name)); break
    except Exception:
        bid = None
    if led is None:
        cands = sorted(list((Q / "state").glob("board*id*.jsonl")) + list((Q / "state").glob("board*id*.tsv")) +
                       list((Q / "dispatch").glob("board*id*.jsonl")) + list((Q / "dispatch").glob("board*id*.tsv")))
        led = cands[-1] if cands else None
    if bid is None and led is None:
        other.append("FAIL ID allocator: tools/board_id.py and its ledger not produced")
    elif led is None or not led.is_file():
        other.append(f"FAIL ID allocator: tools/board_id.py present but no ledger file found ({led or 'none'})")
    else:
        lines = [l for l in led.read_text(errors="ignore").splitlines() if l.strip()]
        ranges, owners, kinds = [], Counter(), Counter()
        for l in lines:
            try:
                r = json.loads(l)
            except ValueError:
                m = re.search(r"T-(\d+)", l)
                r = {"first": int(m.group(1)), "last": int(m.group(1))} if m else {}
            if not isinstance(r, dict):
                continue
            lo = r.get("first", r.get("id", r.get("number")))
            hi = r.get("last", lo)
            try:
                lo, hi = int(str(lo).lstrip("T-")), int(str(hi).lstrip("T-"))
            except (TypeError, ValueError):
                continue
            ranges.append((lo, hi, str(r.get("agent") or r.get("owner") or "?")))
            owners[str(r.get("agent") or r.get("owner") or "?")] += 1
            kinds[str(r.get("kind") or "id")] += 1
        ranges.sort()
        overlaps = sum(1 for (a1, b1, _), (a2, b2, _) in zip(ranges, ranges[1:]) if a2 <= b1)
        ids = [1] * len(ranges)
        dup = overlaps
        span = f"T-{ranges[0][0]} to T-{max(r[1] for r in ranges)}" if ranges else "none"
        line = (f"ID allocator ledger {led}: {len(lines)} allocations ({', '.join(f'{k} {v}' for k, v in kinds.items())}), "
                f"range {span}, {overlaps} overlapping allocations"
                + (", by agent: " + ", ".join(f"{k} {v}" for k, v in owners.most_common(8)) if owners else ""))
        (verified if (ids and dup == 0) else other).append(("PASS " if (ids and dup == 0) else "FAIL ") + line)
    L.append("VERIFIED:")
    L += [f"- {x}" for x in verified] or ["- none"]
    L.append("NOT VERIFIED (failed, pending, attempts):")
    L += [f"- {x}" for x in other] or ["- none"]
    return L


def pct(a, b):
    return f"{(100.0 * a / b):.0f}%" if b else "n/a"


def card_plain(s: str) -> str:
    """Strip markdown glyphs so they never appear as literal characters in the Doc."""
    s = clean(str(s or ""))
    s = s.replace("`", "")
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"\[([^\]]+)\]", r"\1", s)
    s = re.sub(r"^#{1,6}\s+", "", s)
    s = re.sub(r"\s#{1,6}\s+", " ", s)
    s = re.sub(r"#(\d{2,})\b", r"PR \1", s)
    s = s.replace(" | ", " · ")
    s = re.sub(r"^\s*[-*]\s+", "", s)
    s = re.sub(r"/Users/[^/\s]+/T-\d+-([^/\s]+)[^\s]*", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _esc(s: str) -> str:
    return (card_plain(s)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


# Currency, comma-grouped counts, percents, and hour figures only. Not dates or times.
_NUM_RE = re.compile(r"(\$\d[\d,]*\.\d{2}|\b\d{1,3}(?:,\d{3})+\b|\b\d+(?:\.\d+)?%|\b\d+\.\d+\s*h\b)")


def _strong_nums(escaped: str) -> str:
    return _NUM_RE.sub(r"<b>\1</b>", escaped)


def _fmt_when(raw: str) -> str:
    ts = parse_ts(raw) if raw else None
    if ts is None:
        return card_plain(raw) if raw else ""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=ET)
    else:
        ts = ts.astimezone(ET)
    return f"{ts:%b %-d %-I:%M %p} ET"


class _Card:
    """Parallel plain text (local markdown / text paste) and HTML (Google Doc styles)."""

    def __init__(self):
        self.text_parts: list[str] = []
        self.html_parts: list[str] = []

    def title(self, s: str) -> None:
        s = card_plain(s)
        self.text_parts.append(s)
        self.html_parts.append(f"<h1>{_esc(s)}</h1>")

    def h2(self, s: str) -> None:
        s = card_plain(s)
        self.text_parts.extend(["", s])
        self.html_parts.append(f"<h2>{_esc(s)}</h2>")

    def h3(self, s: str) -> None:
        s = card_plain(s)
        self.text_parts.extend(["", s])
        self.html_parts.append(f"<h3>{_esc(s)}</h3>")

    def p(self, s: str, *, strong_first: bool = False) -> None:
        s = card_plain(s)
        if not s:
            return
        self.text_parts.append(s)
        body = _strong_nums(_esc(s))
        if strong_first:
            m = re.match(r"^(\d[\d,]*)(\b.*)$", s)
            if m:
                # &nbsp; after </b> so Google Docs paste does not eat the space (5applications).
                body = f"<b>{_esc(m.group(1))}</b>&nbsp;{_strong_nums(_esc(m.group(2).lstrip()))}"
        self.html_parts.append(f"<p>{body}</p>")

    def ul(self, items) -> None:
        rows = [card_plain(x) for x in items if card_plain(x)]
        if not rows:
            return
        for it in rows:
            self.text_parts.append(f"• {it}")
        lis = "".join(f"<li>{_strong_nums(_esc(it))}</li>" for it in rows)
        self.html_parts.append(f"<ul>{lis}</ul>")

    def table(self, headers, rows) -> None:
        headers = [card_plain(h) for h in headers]
        cleaned = [[card_plain(c) for c in row] for row in rows]
        if not headers or not cleaned:
            return
        self.text_parts.append("  ·  ".join(headers))
        for row in cleaned:
            self.text_parts.append("  ·  ".join(row))

        def cell(v: str, header: bool = False) -> str:
            t = _esc(v)
            if header:
                t = f"<b>{t}</b>"
                bg = "background:#f3f3f3;"
            else:
                t = _strong_nums(t)
                bg = ""
            return f'<td style="border:1px solid #d0d0d0;padding:6px 10px;{bg}">{t}</td>'

        thead = "<tr>" + "".join(cell(h, True) for h in headers) + "</tr>"
        body = "".join("<tr>" + "".join(cell(c) for c in row) + "</tr>" for row in cleaned)
        self.html_parts.append(
            f'<table style="border-collapse:collapse;width:100%">{thead}{body}</table>'
        )

    def finish(self) -> tuple[str, str]:
        text = clean("\n".join(self.text_parts))
        text = re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
        html = "<html><body>" + "".join(self.html_parts) + "</body></html>"
        return text, html


_TICKET_OR_HEX = re.compile(r"\bT-\d{5,}\b|\bPM-\d+\b|\b[0-9a-f]{16,}\b", re.I)
_NEED_RX = re.compile(
    r"add for review|sign[- ]?in|app store|2fa|approve|attach it to version|"
    r"benefits|retry|take-home|take home",
    re.I,
)


def _need_text(s: str) -> str:
    s = card_plain(s)
    s = re.sub(r"^(ALERT:\s*)+", "", s, flags=re.I).strip()
    s = re.sub(r"^Uncovered instinct question needs a human or Grok decision:\s*", "", s, flags=re.I)
    s = _TICKET_OR_HEX.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" :;·-")
    return s[:220]


def _approval_texts(now) -> list[str]:
    try:
        import prenight_report
        lines = prenight_report.approval_batch_lines(now) or []
    except Exception:
        return []
    out = []
    for ln in lines:
        ln = card_plain(ln)
        if not ln or ln.upper().startswith("APPROVAL BATCH"):
            continue
        ln = re.sub(r"^\d+\.\s*", "", ln)
        out.append(_need_text(ln) or ln)
    return [x for x in out if x]


def needs_you_items(data: dict, nr_rows: list, approval: list[str]) -> list[str]:
    """One to three plain-language items Rodney actually has to act on. No ticket ids."""
    items: list[str] = []
    seen: list[str] = []

    def add(raw: str) -> None:
        s = _need_text(raw)
        if not s or len(s) < 12 or len(items) >= 3:
            return
        low = s.lower()
        amts = re.findall(r"\$\d[\d,]*\.\d{2}", low)
        if "benefits" in low:
            key = "benefits|" + (amts[0] if amts else "")
        elif "safe 6.0" in low or "add for review" in low:
            key = "safe6-review"
        else:
            key = re.sub(r"[^a-z0-9]+", "", low)[:72]
        for prev in seen:
            if key == prev or (key and (key in prev or prev in key or key[:40] == prev[:40])):
                return
        seen.append(key)
        items.append(s)

    for x in approval:
        add(x)
    for d in data.get("products_detail") or []:
        nxt = d.get("next") or ""
        if _NEED_RX.search(str(nxt)):
            prod = d.get("product") or "Product"
            add(f"{prod}: {nxt}")
    # Prefer real questions, newest last in the ledger, skip near-duplicate overdue notes.
    ranked = []
    for when, _task, question in nr_rows:
        q = _need_text(question)
        if not q:
            continue
        score = 2 if "?" in q else 0
        if _NEED_RX.search(q):
            score += 3
        ranked.append((score, when or "", q))
    ranked.sort(key=lambda t: (-t[0], t[1]))
    for _score, _when, q in ranked:
        add(q)
    if len(items) < 3:
        for n in data.get("next") or []:
            if re.search(r"(?i)rodney|sign-in|take-home|add for review|benefits", n or ""):
                add(n)
            if len(items) >= 3:
                break
    return items[:3]


def health_lines(now, cap: dict) -> list[str]:
    lines = []
    try:
        import results_report as rr
        mini = rr.live_mini_ops_metric(Q, dt.datetime.now(ET))
        if mini:
            lines.append(card_plain(mini))
    except Exception:
        bits = []
        if cap.get("disk_free_gib") is not None:
            bits.append(f"disk {cap['disk_free_gib']} GiB free")
        if cap.get("headless_cap") is not None:
            bits.append(f"headless cap {cap['headless_cap']} ({cap.get('headless_state', '?')})")
        if bits:
            lines.append("Mini: " + "; ".join(bits) + ".")
    usage = []
    try:
        import results_report as rr
        usage.append(card_plain(rr.grok_usage_line(Q, now)))
    except Exception:
        pass
    if cap.get("claude_week") is not None:
        usage.append(f"Claude weekly usage {cap.get('claude_week')}%, resets {cap.get('claude_reset')}.")
    if usage:
        lines.append(" ".join(x for x in usage if x))
    return lines[:2] or ["Health snapshot unavailable."]


def bottom_line(receipts: list, revenue_line: str, shipped: list[str]) -> list[str]:
    n = len(receipts)
    if n:
        names = ", ".join(dict.fromkeys((r.get("company") or "").strip() or "unnamed" for r in receipts))
        apps = f"{n} application{'s' if n != 1 else ''} submitted with receipts ({names})."
    else:
        apps = "No applications submitted with receipts this window."
    money_line = card_plain(revenue_line) or "Revenue collected: not available."
    # Bottom line keeps the collected amount only; the drafts caveat stays in Revenue.
    money_line = re.sub(r"\s*\(live read [^)]+\)", "", money_line)
    money_line = re.sub(r"(?i)\s*Proposals and drafts are not revenue\.?", "", money_line)
    money_line = re.sub(r"\s{2,}", " ", money_line).strip()
    if money_line and not money_line.endswith("."):
        money_line += "."
    if shipped:
        ship = "Shipped to users: " + "; ".join(shipped) + "."
    else:
        ship = "Nothing shipped to users this window."
    return [apps, money_line, ship]


def _shipped_whats(data: dict) -> list[str]:
    out = []
    try:
        import results_report as rr
        skip = set(rr.NOT_IN_HANDS) | {rr.STAGED}
    except Exception:
        skip = {"code merged", "staged"}
    for x in data.get("items") or []:
        if x.get("section") != "products" or x.get("label") in skip:
            continue
        what = card_plain(x.get("what") or x.get("short") or "")
        if what:
            out.append(what)
    return out


def _receipt_rows(receipts: list) -> tuple[list[str], list[list[str]]]:
    rows = []
    have_role = False
    for r in receipts:
        company = (r.get("company") or "").strip() or "unnamed"
        role = (r.get("role") or r.get("title") or r.get("job") or "").strip()
        if role:
            have_role = True
        when = _fmt_when(r.get("confirmed_at") or r.get("recorded_at_et") or r.get("confirmed_at_et") or "")
        rows.append([company, role, when, "Confirmation on file"])
    if have_role:
        headers = ["Company", "Role", "When", "Receipt"]
        body = [[c, r or "not listed", w, rec] for c, r, w, rec in rows]
    else:
        headers = ["Company", "When", "Receipt"]
        body = [[c, w, rec] for c, r, w, rec in rows]
    return headers, body


def build(now, test: bool) -> tuple[str, str, str, list[str]]:
    names = {}
    for r in tsv(Q / "dispatch" / "launched.tsv"):
        if len(r) >= 2:
            names[r[0]] = r[1]
    today = collect(Window(now - dt.timedelta(hours=24), now), names)
    yday = collect(Window(now - dt.timedelta(hours=48), now - dt.timedelta(hours=24)), names)
    title = ("TEST (not final data) " if test else "") + f"Morning report {now:%A, %B %-d, %Y}"
    data: dict = {}
    try:
        import results_report as rr
        data = rr.daily_data(now, 24, collected=today, live=not test)
    except Exception as e:  # never lose the card because the results block failed
        data = {"_error": f"{type(e).__name__}: {str(e)[:160]}"}

    receipts = receipt_backed_applications(Window(now - dt.timedelta(hours=24), now))
    receipts_y = receipt_backed_applications(Window(now - dt.timedelta(hours=48), now - dt.timedelta(hours=24)))
    m = money()
    paid = m.get("paid_sessions") or []
    total = sum(float(x.get("amount") or 0) for x in paid) / 100.0 if paid else 0.0
    revenue_line = data.get("revenue_line") or (
        f"Revenue collected: ${total:,.2f} from {len(paid)} paid Stripe sessions this month "
        f"(live read {m.get('as_of') or 'unknown time'}). Proposals and drafts are not revenue."
    )
    shipped = _shipped_whats(data)
    headlines = bottom_line(receipts, revenue_line, shipped)
    approval = _approval_texts(now)
    nr = needs_rodney()
    needs = needs_you_items(data, nr, approval)
    cap = capacity()
    health = health_lines(now, cap)

    c = _Card()
    c.title(title)
    window = data.get("window") or (
        f"{now - dt.timedelta(hours=24):%a %b %-d %-I:%M %p} to {now:%a %b %-d %-I:%M %p} ET"
    )
    c.p(f"Window: {window}. Compared with the 24 hours before.")
    if test:
        c.p("THIS IS A TEST DOC from a dry run. Numbers are real ledger reads but the window is not final.")

    c.h2("Bottom line")
    for i, line in enumerate(headlines):
        c.p(line, strong_first=(i == 0))

    c.h2("Results")
    c.h3("Applications")
    if receipts:
        c.p(headlines[0], strong_first=True)
        headers, rows = _receipt_rows(receipts)
        c.table(headers, rows)
    else:
        c.p("No applications submitted with receipts this window.")

    c.h3("Revenue")
    c.p(revenue_line)

    c.h3("Shipped")
    if shipped:
        c.ul(shipped)
    else:
        c.p("Nothing shipped to users this window.")

    built = []
    for b in data.get("built") or []:
        built.append(card_plain(re.sub(r"^\[code merged\]\s*", "", card_plain(b))))
    if built:
        c.h3("Built, not yet in users' hands")
        c.ul(built)

    c.h2("Needs you")
    if needs:
        c.ul(needs)
    else:
        c.p("Nothing that needs you right now.")

    c.h2("Health")
    for line in health:
        c.p(line)

    # Details: same facts and grading as before, formatted, ticket paths and ids allowed here.
    c.h2("Details")
    if data.get("_error"):
        c.p(f"Results block unavailable ({data['_error']}).")

    products = data.get("products_detail") or []
    if products:
        c.h3("Product status")
        rows = []
        for d in products:
            rows.append([
                d.get("product") or "?",
                d.get("in_users_hands") or "nothing new",
                d.get("advanced") or "no change",
                d.get("next") or "",
            ])
        c.table(["Product", "In users' hands", "Advanced", "Next"], rows)

    if data.get("failures"):
        c.h3("Open constraints")
        c.ul(data.get("failures") or [])

    if data.get("binding_constraint_lines"):
        c.h3("Binding constraints")
        c.ul(data.get("binding_constraint_lines") or [])

    nxt = data.get("next") or []
    if nxt:
        c.h3("Next outcomes we are pursuing")
        c.ul(nxt)

    if data.get("bets_lines"):
        c.h3("Bets scoreboard")
        c.ul(data.get("bets_lines") or [])

    if approval:
        c.h3("Approval batch")
        c.ul(approval)

    # Operations counts (same sources as the previous card).
    c.h3("Operations")
    ops = list(data.get("operations") or [])
    if data.get("workstreams"):
        try:
            import results_report as rr
            ops.append("Per-workstream (verified tickets, what they produced):")
            ops += rr.workstream_lines(data["workstreams"])
        except Exception:
            pass
    if ops:
        c.ul(ops)
    c.p(f"Yesterday: finished {yday['attempts']:,}; verified {len(yday['verified']):,}; "
        f"failed {len(yday['failed']):,}; blocked {len(yday['blocked']):,}; "
        f"deferred {yday['deferred']:,}; Codex launches {yday['codex_launches']:,}.")
    c.p("VERIFIED means VERIFY.sh passed (or Stripe shows paid). Everything under Not verified is an attempt, queued work, or a promise.")

    def _goal_rows(recs, ycount):
        byg_t, byg_y = defaultdict(list), Counter()
        for rec in recs:
            byg_t[goal_of(rec["name"])].append(rec)
        for rec in ycount:
            byg_y[goal_of(rec["name"])] += 1
        return byg_t, byg_y

    byg_t, byg_y = _goal_rows(today["verified"], yday["verified"])
    c.h3("Verified work by goal")
    c.p(f"VERIFIED: {len(today['verified'])} tickets passed verification (yesterday: {len(yday['verified'])}).")
    goal_rows = []
    seen_goals = set()
    for g, _ in GOALS:
        if g in seen_goals:
            continue
        seen_goals.add(g)
        recs = byg_t.get(g, [])
        if not recs and not byg_y.get(g):
            continue
        examples = ", ".join(short(rec["name"]) for rec in recs[:5])
        goal_rows.append([g, str(len(recs)), str(byg_y.get(g, 0)), examples])
    if goal_rows:
        c.table(["Goal", "Today", "Yesterday", "Examples"], goal_rows)
    c.p(f"NOT VERIFIED: {len(today['failed'])} failed verification, {len(today['blocked'])} blocked, "
        f"{today['deferred']} deferred runs (yesterday: {len(yday['failed'])} / {len(yday['blocked'])} / {yday['deferred']}).")

    c.h3("Independent specialist completions")
    def spec(recs):
        out = []
        for rec in recs:
            o = provenance(rec["folder"]) if rec["folder"] else ""
            if re.search(r"handoff-(instinct|dots)", rec["name"]) or (o and o != "mini"):
                out.append((o or "handoff", rec))
        return out
    st, sy = spec(today["verified"]), spec(yday["verified"])
    c.p("VERIFIED: " + f"{len(st)} (yesterday: {len(sy)}). By origin: " +
        (", ".join(f"{k} {v}" for k, v in Counter(o for o, _ in st).most_common()) or "none") + ".")
    if st:
        c.ul([f"{o}: {short(rec['name'])}" for o, rec in st[:6]])
    sf = [r for r in today["failed"] + today["blocked"] if re.search(r"handoff-(instinct|dots)", r["name"])]
    c.p(f"NOT VERIFIED: {len(sf)} specialist handoffs failed or blocked; deferred handoff runs are counted above.")

    c.h3("Money actually collected")
    c.p(f"VERIFIED (Stripe read, {m.get('as_of') or 'unknown time'}): {len(paid)} paid checkout sessions this month, ${total:,.2f}. "
        f"Possibly-real paid: {m.get('paid_real')}. Offer receipts paid total: {m.get('receipts_paid')} (checked {m.get('receipts_check') or 'n/a'}).")
    c.p("Yesterday comparison: the Stripe snapshot is month-to-date; a change shows up as a higher count than the previous report.")
    c.p("NOT VERIFIED: proposals, quotes and drafts are not money.")

    c.h3("Product tickets")
    pt, py = byg_t.get("Products", []), byg_y.get("Products", 0)
    c.p(f"VERIFIED: {len(pt)} product tickets passed (yesterday: {py}).")
    if pt:
        c.ul([short(rec["name"]) for rec in pt[:8]])
    pf = [r for r in today["failed"] if goal_of(r["name"]) == "Products"]
    c.p(f"NOT VERIFIED: {len(pf)} product attempts failed verification.")

    c.h3("Applications (with receipt ids)")
    at = byg_t.get("Applications and jobs", [])
    ay = byg_y.get("Applications and jobs", 0)
    c.p(f"VERIFIED: {len(receipts)} applications with an ATS receipt or confirmation email (yesterday: {len(receipts_y)}).")
    if receipts:
        detail_rows = []
        for rec in receipts:
            detail_rows.append([
                rec.get("company") or "unnamed",
                rec.get("role") or rec.get("title") or rec.get("job") or "not listed",
                rec.get("message_id") or rec.get("proof") or "",
                _fmt_when(rec.get("confirmed_at") or ""),
            ])
        c.table(["Company", "Role", "Receipt id", "When"], detail_rows)
    c.p(f"NOT VERIFIED: {len(at)} job tickets passed VERIFY.sh in this window (yesterday: {ay}); "
        "a VERIFY pass is not a submitted application. An application without an ATS receipt or confirmation email is an attempt, not a result.")

    c.h3("Relationships and opportunities")
    c.p(f"New opportunities recorded: {sum(today['opps_new'].values())} (yesterday: {sum(yday['opps_new'].values())}). "
        "By state: " + (", ".join(f"{k} {v}" for k, v in today["opps_new"].most_common(6)) or "none") + ".")
    c.p(f"Existing opportunities touched: {sum(today['opps_moved'].values())} (yesterday: {sum(yday['opps_moved'].values())}).")
    rt = byg_t.get("Relationships and outreach", [])
    c.p(f"VERIFIED relationship tickets: {len(rt)} (yesterday: {byg_y.get('Relationships and outreach', 0)}).")
    if rt:
        c.ul([short(rec["name"]) for rec in rt[:5]])

    c.h3("Problems auto-fixed")
    c.p(f"VERIFIED: {len(today['recovered'])} tickets failed once and then passed on an automatic retry (yesterday: {len(yday['recovered'])}).")
    if today["recovered"]:
        c.ul([f"{rec['key']} {short(rec['name'])}" for rec in today["recovered"][:6]])
    c.p(f"NOT VERIFIED: {len(today['failed'])} attempts are still failing or waiting for a retry.")

    c.h3("Cost and productive capacity")
    c.p(f"Codex launches: {today['codex_launches']} (yesterday: {yday['codex_launches']}). Verified per launch: "
        f"{pct(len(today['verified']), today['codex_launches'])} (yesterday: {pct(len(yday['verified']), yday['codex_launches'])}).")
    c.p(f"Finished attempts: {today['attempts']} (yesterday: {yday['attempts']}); verified share {pct(len(today['verified']), today['attempts'])}.")
    c.p(f"Claude weekly usage: {cap.get('claude_week')}% (resets {cap.get('claude_reset')}). Gemini: {cap.get('gemini')}"
        + ("; Antigravity sign-in expired, so Gemini work reroutes to Codex." if cap.get("gemini_auth_expired") else "."))
    c.p(f"Headless cap {cap.get('headless_cap', '?')} ({cap.get('headless_state', '?')}), disk free {cap.get('disk_free_gib', '?')} GiB. "
        "Grok and Claude credits: none purchased (policy holds purchase and payment kinds).")

    c.h3("Open decisions")
    c.p(f"{len(nr)} open rows in the needs-you list.")
    if nr:
        c.ul([f"{when} {card_plain(task)}: {card_plain(q)[:180]}" for when, task, q in nr[-8:]])
    if cap.get("gemini_auth_expired"):
        c.ul(["Sign in to Antigravity on the Mini to bring the Gemini lane back."])

    c.h3("Next work underway")
    rs = ready_summary(now)
    c.p(f"Running now: {rs['live']} runner processes. Eligible in ready/: " +
        ", ".join(f"VALUE {k} {v}" for k, v in sorted(rs["by_value"].items())) + f" ({rs['total']} folders, HOLD excluded).")
    if rs["upcoming"]:
        c.p("Scheduled in the next 12 hours (queued, not results):")
        c.ul([f"{nb:%a %-I:%M %p} VALUE {v} {nm}" for nb, v, nm in rs["upcoming"]])

    c.h3("Board restore, sync and continuity proofs")
    c.ul(continuity_section())

    c.h3("Overnight vs last night's expectations")
    try:
        import prenight_report
        c.ul(prenight_report.compare_lines(now, learn=not test))
    except Exception as e:  # never lose the morning card because the comparison failed
        c.p(f"Comparison unavailable ({type(e).__name__}: {str(e)[:160]}).")

    text, html = c.finish()
    return title, text, html, headlines


def write_url(lines: list[str]) -> None:
    REPORTS.mkdir(parents=True, exist_ok=True)
    tmp = URL_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.replace(tmp, URL_FILE)


def log_event(detail: str, queue: Path | None = None) -> None:
    try:
        with (Path(queue or Q) / "events.log").open("a") as fh:
            fh.write(f"{dt.datetime.now(ET):%Y-%m-%d %H:%M:%S} ET\tmorning-report-doc\tmorning-report-doc\t{detail}\n")
    except OSError:
        pass


DELIVERY_DIR = Q / "state" / "morning-report"


def _parse_generated_at(line: str):
    m = re.match(r"generated_at:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line or "")
    return dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET) if m else None


def read_url_file(path: Path | None = None) -> dict:
    """Parse reports/morning-report-latest-url.txt into {generated_at, generated_line, url, title, mode}."""
    out = {"generated_at": None, "generated_line": "", "url": "", "title": "", "mode": ""}
    try:
        lines = (path or URL_FILE).read_text(errors="ignore").splitlines()
    except OSError:
        return out
    for ln in lines:
        if ln.startswith("generated_at:"):
            out["generated_line"] = ln.strip()
            out["generated_at"] = _parse_generated_at(ln)
        elif ln.startswith("url:"):
            out["url"] = ln[4:].strip()
        elif ln.startswith("title:"):
            out["title"] = ln[6:].strip()
        elif ln.startswith("mode:"):
            out["mode"] = ln[5:].strip()
    return out


def delivery_marker(queue: Path, generated_at) -> Path:
    return Path(queue) / "state" / "morning-report" / f"card-delivered-{generated_at:%Y%m%d-%H%M%S}"


def slack_card_text(url: str, title: str, generated_at=None, headlines: list[str] | None = None) -> str:
    """Short Slack body: date, three headline lines, the Doc link. No em dashes."""
    if headlines:
        if generated_at is not None:
            date = f"{generated_at:%A, %B %-d, %Y}"
        else:
            date = title
        lines = [f"Morning report, {date}"] + [card_plain(h) for h in headlines[:3]] + [url]
        return clean("\n".join(lines))
    return clean(f"Morning report is ready: {title}\n{url}")


def deliver_card(url: str, title: str, generated_at, queue: Path | None = None, poster=None,
                 headlines: list[str] | None = None) -> bool:
    """Deliver the built card to Rodney: ONE short post to #needs-rodney (webhook, same path as every other status
    post), then write a marker tied to this exact build so the guard can tell delivered from not delivered.
    Dec 5 2026 root cause: nothing ever delivered the Doc card. The 7:30 AM post only sent an older text report.
    Dec 6 2026: post is date, three headline lines, and the link."""
    q = Path(queue or Q)
    text = slack_card_text(url, title, generated_at, headlines)
    try:
        if poster is not None:
            ok = bool(poster("needs-rodney", text))
        else:
            # --now: slack_post.py without it routes through slack_rate (digest queue) and exits 0 on "queued",
            # which is how a card can look delivered and never land. Success means a real HTTP 200 only.
            r = subprocess.run(["/usr/bin/python3", str(q / "tools" / "slack_post.py"), "--now", "needs-rodney", text],
                               capture_output=True, text=True, timeout=60)
            ok = r.returncode == 0 and "ok HTTP 200" in (r.stdout or "")
    except Exception:  # noqa: BLE001 - delivery trouble must not lose the card; the guard will alert
        ok = False
    if ok:
        m = delivery_marker(q, generated_at)
        try:
            m.parent.mkdir(parents=True, exist_ok=True)
            m.write_text(json.dumps({"generated_at": f"{generated_at:%Y-%m-%d %H:%M:%S} ET", "url": url,
                                     "delivered_at": f"{dt.datetime.now(ET):%Y-%m-%d %H:%M:%S} ET",
                                     "channel": "needs-rodney"}) + "\n")
        except OSError:
            ok = False
    log_event(f"morning-card-delivered={'yes' if ok else 'NO'} channel=needs-rodney url={url}", q)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--test", action="store_true", help="label the Doc TEST (dry run)")
    ap.add_argument("--no-doc", action="store_true", help="write Markdown only")
    ap.add_argument("--no-deliver", action="store_true", help="build the Doc but do not post to Slack")
    ap.add_argument("--now", help="override report time, ET 'YYYY-MM-DD HH:MM'")
    a = ap.parse_args()
    now = parse_ts(a.now) if a.now else dt.datetime.now(ET)
    title, text, html, headlines = build(now, a.test)
    REPORTS.mkdir(parents=True, exist_ok=True)
    md = REPORTS / f"morning-report-doc-{now:%Y%m%d}{'-TEST' if a.test else ''}.md"
    md.write_text(text)
    stamp = f"generated_at: {dt.datetime.now(ET):%Y-%m-%d %H:%M:%S} ET"
    url, detail = "", "skipped (--no-doc)"
    if not a.no_doc:
        try:
            payload = {"title": title, "text": text, "html": html}
            p = subprocess.run(["/opt/homebrew/bin/node", str(Q / "tools" / "gdoc_create.mjs")],
                               input=json.dumps(payload),
                               capture_output=True, text=True, timeout=900, cwd=str(Q))
            res = json.loads((p.stdout or "{}").strip().splitlines()[-1] or "{}")
            url, detail = (res.get("url") or ""), res.get("detail", "")
            if not res.get("ok"):
                url_note = f" (Doc created but body not confirmed: {url})" if url else ""
                detail = f"doc failed: {detail}{url_note}"
                url = ""
        except Exception as exc:  # noqa: BLE001 - the report must still land locally
            detail = f"doc failed: {type(exc).__name__}: {exc}"[:300]
    if url:
        write_url([stamp, f"url: {url}", f"title: {title}", f"mode: {'TEST' if a.test else 'FINAL'}", f"local_markdown: {md}"])
    else:
        write_url([stamp, f"url: FALLBACK {md}", f"title: {title}", f"mode: {'TEST' if a.test else 'FINAL'}",
                   f"reason: {detail}", f"local_markdown: {md}"])
    log_event(f"mode={'TEST' if a.test else 'FINAL'} url={url or 'FALLBACK'} md={md.name} {detail[:160]}")
    delivered = None
    if url and not a.test and not a.no_doc and not a.no_deliver:
        delivered = deliver_card(url, title, _parse_generated_at(stamp) or dt.datetime.now(ET),
                                 headlines=headlines)
    print(json.dumps({"url": url, "markdown": str(md), "detail": detail, "url_file": str(URL_FILE),
                      "delivered": delivered, "headlines": headlines}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
