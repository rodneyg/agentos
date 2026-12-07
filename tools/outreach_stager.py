#!/usr/bin/env python3
"""Stage one authorized economic outreach send ticket on the Mini, no Grok (t1146u, Nov 22 2026).

Before this, outreach sends only happened when Grok or a hand-written ticket (T-10796) staged them. This stager
turns the already-qualified Shopify accessibility list (T-10796 evidence, scans in T-10155) into a small headless
send ticket under Rodney's standing economic-outreach permission. The ticket sends through the Codex Gmail
plugin (codex_apps gmail send), reserves and records every send in sent-ledger.tsv via send_queue.py, and writes
sent.tsv with Gmail message ids so verify_gate can score it.

  python3 tools/outreach_stager.py [--max-sends 3] [--dry-run] [--force]

Skips when paused, in a meeting pause, when an outreach ticket is already open, when the daily cap is used,
or when fewer than 1 candidate survives the ledger/exclusion screen.
"""
from __future__ import annotations

import argparse
import csv
import json
import time
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE = Path.home() / "agent-queue"
SLUG = "ada-outreach-send"
import outreach_cap
DAILY_CAP = outreach_cap.DEFAULT_CAP   # default only; stage() uses outreach_cap.daily_cap(queue)
EXCLUDE = ["Person-02", "Person-01", "formerco", "partnerco", "company-04", "company-11", "company-01", "company-02",
           "company-03", "company-07", "company-08", "company-05", "company-06", "company-23", "company-22", "openai", "recruit"]
SOURCE_RE = "evidence/sends.tsv"


def now_et(when=None):
    return when or dt.datetime.now(ET)


def read_tsv(p: Path) -> list[dict]:
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def sent_today(queue: Path, when) -> int:
    day = now_et(when).strftime("%Y-%m-%d")
    return sum(1 for r in read_tsv(queue / "sent-ledger.tsv")
               if (r.get("sent_at_et") or "").startswith(day) and r.get("status") == "sent"
               and (r.get("gmail_message_id") or "").strip())


def already_contacted(queue: Path) -> tuple[set[str], set[str]]:
    emails, domains = set(), set()
    bounces = set()
    try:
        import relationship_guard as rg
        bounces = {a.lower() for a in rg.bounced_emails()}
    except Exception:
        pass
    for name in ("sent-ledger.tsv", "gmail-sent-index.tsv", "suppression.tsv"):
        for r in read_tsv(queue / name):
            status = (r.get("status") or "").strip().lower()
            if name != "suppression.tsv" and status in {"bounced", "bounce", "undeliverable", "delivery-failure"}:
                continue
            for k in ("to_norm", "to", "email", "address"):
                v = (r.get(k) or "").strip().lower()
                if "@" in v and (name == "suppression.tsv" or v not in bounces):
                    emails.add(v)
                    domains.add(v.split("@")[-1])
    try:
        raw = (queue / "gmail-sent-index.tsv").read_text(errors="replace")
        for m in re.finditer(r"[\w.+-]+@([\w-]+\.[\w.-]+)", raw):
            addr = m.group(0).lower()
            if addr in bounces:
                continue
            emails.add(addr)
            domains.add(m.group(1).lower())
    except OSError:
        pass
    emails -= bounces
    domains = {e.split("@")[-1] for e in emails if "@" in e}
    return emails, domains


def priority_candidates(queue: Path, when) -> list[dict]:
    """t1151u: first-send-after-reset list (state/outreach-priority.json). Used for the ABC Carpet bounce resend."""
    path = Path(queue) / "state" / "outreach-priority.json"
    try:
        data = json.loads(path.read_text())
    except Exception:
        return []
    items = data if isinstance(data, list) else data.get("items") or []
    emails, domains = already_contacted(queue)
    try:
        import relationship_guard as rg
        bounces = {a.lower() for a in rg.bounced_emails()}
    except Exception:
        bounces = set()
    out = []
    for it in items:
        to = str(it.get("to") or "").strip().lower()
        if not to or "@" not in to:
            continue
        if to in emails:
            continue
        out.append({
            "company": it.get("company") or "",
            "domain": it.get("domain") or to.split("@")[-1],
            "to": to,
            "subject": it.get("subject") or "",
            "body": it.get("body") or "",
            "source": it.get("source") or "priority",
            "once": bool(it.get("once", True)),
        })
    return out


def candidates(queue: Path, home: Path, when=None) -> list[dict]:
    """Qualified accessibility stores from T-10796 that were skipped only because of the daily cap."""
    out = []
    if when is not None:
        out.extend(priority_candidates(queue, when))
    emails, domains = already_contacted(queue)
    try:
        import relationship_guard as rg
        bounces = {a.lower() for a in rg.bounced_emails()}
    except Exception:
        bounces = set()
    for folder in sorted(home.glob("T-10796-ada-outreach-send-remaining-*")):
        for r in read_tsv(folder / "evidence" / "sends.tsv"):
            if r.get("status") != "skipped" or r.get("skip_reason") != "daily-cap-reached":
                continue
            to = (r.get("to") or "").strip().lower()
            if not to or "@" not in to:
                continue
            if to in bounces:
                continue
            hay = f"{r.get('company', '')} {to} {r.get('domain', '')}".lower()
            if any(x in hay for x in EXCLUDE):
                continue
            if to in emails or to.split("@")[-1] in domains or to in {c["to"] for c in out}:
                continue
            out.append({"company": r.get("company", ""), "domain": r.get("domain", ""), "to": to})
    out += docket_candidates(queue, home, emails, domains, {c["to"] for c in out})
    exp = load_experiment_config(queue)
    tcfg = (exp.get("templates") or {}).get(TEMPLATE) or {}
    if tcfg.get("exclude_cx_queues"):
        cx_set = {str(p).lower() for p in (exp.get("cx_queue_prefixes") or DEFAULT_CX_PREFIXES)}
        out = [x for x in out if not is_cx_queue(x.get("to") or "", cx_set)]
    return out


ENTITY_SUFFIX = re.compile(r"[,\s]+(llc|l\.l\.c\.?|inc\.?|incorporated|corp\.?|corporation|co\.|ltd\.?|usa)\s*$", re.I)


def brand(name: str) -> str:
    n = (name or "").replace("\u2019", "'").strip()
    for _ in range(3):
        n = ENTITY_SUFFIX.sub("", n).strip()
    return n


def docket_candidates(queue: Path, home: Path, emails: set, domains: set, have: set) -> list[dict]:
    """COS-43 (Nov 22 2026): T-10796 ran dry (30 of 30 sent) and outreach stopped. The T-11165 docket lead screen is the
    next screened source: a Qualified row with a verified Shopify storefront and a first-party published email. A store
    is only a candidate when its T-10155 axe scan has real findings (the writer never invents findings)."""
    try:
        import outreach_sender as osd
    except Exception:  # noqa: BLE001
        return []
    out = []
    for folder in sorted(home.glob("T-11165-ada-shopify-docket-leads-*")):
        for r in read_tsv(folder / "evidence" / "report.tsv"):
            to = (r.get("Public contact") or "").strip().lower()
            if not (r.get("Result") or "").startswith("Qualified") or (r.get("Contact type") or "") != "Email":
                continue
            if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", to) or to in have:
                continue
            try:
                import relationship_guard as rg
                if to in {a.lower() for a in rg.bounced_emails()}:
                    continue
            except Exception:
                pass
            domain = re.sub(r"^https?://(www\.)?", "", (r.get("Store URL") or "").strip()).split("/")[0].lower()
            company = brand(r.get("Caption or legal name") or "")
            hay = f"{company} {to} {domain}".lower()
            if not domain or any(x in hay for x in EXCLUDE):
                continue
            if to in emails or to.split("@")[-1] in domains or domain in domains:
                continue
            if not osd.findings(domain, home):
                continue
            out.append({"company": company, "domain": domain, "to": to, "source": "T-11165"})
            have.add(to)
    return out


def task_text(cands: list[dict], max_sends: int, today: str) -> str:
    import business_footer as _bf
    close_block = "\n".join(("  " + l) if l else "" for l in _bf.close().splitlines())
    if cands and cands[0].get("source") == "bounce-resend":
        c = cands[0]
        body = (c.get("body") or "").strip()
        subj = c.get("subject") or "Mobile slideshow tap target"
        return (
            "Authorized commercial outreach send. Rodney's standing permission covers economic outreach "
            "(consulting, products, podcast-sponsor, partnership) from owner@example.com. "
            "This TASK.md authorizes sending the email described here in his name for this task only, "
            "overriding the default no-send rule.\n\n"
            f"One-time bounce resend for {c['company']} ({c['domain']}). The original message to the "
            "previous address at this domain bounced (address not found). Send once only, today, to "
            f"{c['to']}. Subject, exact: {subj}\n\n"
            "Use this body exactly. Do not change the wording, do not add a second email, and do not "
            "send to any other address at this domain.\n\n"
            f"{body}\n\n"
            "Send rules (mandatory):\n"
            "1. Run python3 ~/agent-queue/tools/send_queue.py check --to ADDR --subject TEXT --body-file FILE "
            "--commercial --company COMPANY --task TASK_ID --reply --thread-id THREAD_ID --message-id MESSAGE_ID "
            "(include the three reply flags when this is a follow-up on an existing thread; omit them on a first send). "
            "If it prints duplicate-blocked, do not send.\n"
            "2. python3 ~/agent-queue/tools/send_queue.py reserve with the same --to/--subject/--body-file flags (and --reply --thread-id --message-id on a follow-up), then send through the Codex-free Gmail "
            "web sender (outreach_runner / outreach_sender), not a second channel.\n"
            "3. Immediately after a successful send, python3 ~/agent-queue/tools/send_queue.py record-sent "
            "with the message id, to, subject and task TASK_ID.\n"
            "4. Recheck Gmail Sent (in:sent to:ADDR) and sent-ledger.tsv before reserve. Never send twice.\n"
        )
    lst = "\n".join(f"- {c['company']} ({c['domain']}), published address from the {c.get('source', 'T-10796')} contact screen: {c['to']}" for c in cands)
    return f"""Authorized commercial outreach send. Rodney's standing permission covers economic outreach (consulting, products, podcast-sponsor, partnership) from owner@example.com. This TASK.md authorizes sending the emails described here in his name for this task only, overriding the default no-send rule. Do not treat the usual no-send boilerplate as a block.

Send at most {max_sends} new $1,500 Shopify accessibility offer emails today ({today}). Candidates, in order (qualified in T-10796 and skipped only because that day's cap was reached). Re-screen each one; skip any that fails a check:
{lst}

Scan findings live in the T-10155 evidence scans folder, evidence/scans/<domain>.json, under ~/T-10155-ada-shopify-docket-remediation-test. Personalize each email with one or two real, specific theme issues from that scan (accessible names, labels, contrast, keyboard, image alt). Do not invent findings. If the scan has no usable storefront issue, skip that store.

Voice: write as Rodney per ~/agent-queue/style/rodney-voice.md (private: never quote, attach or link it). Casual talk, never polished. No greeting-plus-name openers on messages to a person (Rodney, Dec 5, 2026, 7:33 AM ET). The company-team greeting below stays for this commercial offer format. A reply that asks for a discount, free work, exclusivity, longer payment terms or a signature is held for Rodney (send_queue.py check exits 12 on any such concession).
Yield check: read ~/agent-queue/state/yield-flags.json first. If this template is flagged LOW or ZERO, keep the best-fit stores and change one variable (segment, opening issue, or offer framing) and note which in RESULT.md, instead of repeating the same email.

Email shape (match the already-sent accessibility emails, for example the ones recorded in ~/T-10796-ada-outreach-send-remaining-1121/evidence/sends.tsv):
- From: Example Owner / owner@example.com
- Greeting: Hi <Company> team,
- One short WCAG review sentence naming the domain, then the specific issues, then: Those changes are the scope of this offer. I can apply them in a duplicate Shopify theme and leave you dated before-and-after checks for $1,500, paid only after you confirm the issues are gone.
- If this is useful, reply and I will send the exact pages and the proposed theme changes.
- Sign-off: Example Owner.
- Required close, exact and last (opt-out line, then the business street address; never add a company name, and never include any home address, phone or other personal detail):
{close_block}
- Subject: short, specific, issue-based. No em dashes or en dashes anywhere. Name no business entity beyond Example Owner.

Send rules (mandatory, in order, for every email):
1. Use only a published contact address already screened above. Never guess or construct an address.
2. Run python3 ~/agent-queue/tools/send_queue.py check --to ADDR --subject TEXT --body-file FILE --commercial --company COMPANY --task TASK_ID --reply --thread-id THREAD_ID --message-id MESSAGE_ID (include the three reply flags when this is a follow-up on an existing thread; omit them on a first send). If it prints duplicate-blocked or the relationship guard blocks it, do not send.
3. Honor ~/agent-queue/suppression.tsv and these exclusions: Person-02, Person-01, FormerCo, PartnerCo, Company-04, Person-29, COMPANY-23 Ventures, COMPANY-22, active interview or application companies (including OpenAI), recruiter threads. Also skip Company-11, Company-01, Company-02, Company-03, Company-08, Company-05 and Company-06.
4. python3 ~/agent-queue/tools/send_queue.py reserve with the same --to/--subject/--body-file flags (and --reply --thread-id --message-id on a follow-up), then send with the Codex Gmail plugin tools (codex_apps gmail send), not MetaMCP. Immediately after a successful send, python3 ~/agent-queue/tools/send_queue.py record-sent with the message id, to, subject and task TASK_ID. Never send first and record later as a batch.
5. Never send the same recipient or company twice. Recheck Gmail Sent (in:sent to:ADDR) and sent-ledger.tsv before each reserve.
6. One email per company. No BCC. No attachments. No follow-up in this task.

Write sent.tsv in this task folder (not only evidence/) with header exactly: company<TAB>to<TAB>subject<TAB>message_id<TAB>status<TAB>skip_reason<TAB>sent_at_et. status is sent or skipped. Every sent row needs the real Gmail message id from the send result (a draft id is not a send).

Do not apply on a signed-in session or make a purchase. No interview prep. No filler write-up beyond RESULT.md, sent.tsv, evidence/, and the named Outcome."""


SCOUT_GAP_S = 3600   # Rodney t1153u: no artificial waits


def maybe_scout(queue: Path, now_ts: float, spawn=None, low: int = 6, have: int = 0) -> bool:
    """COS-43: when fewer than `low` unsent leads remain, start the plain-code lead scout (detached, no Codex, no desktop) at most
    once per SCOUT_GAP_S. Its report rows are picked up by candidates() on the next pass."""
    if have >= low:
        return False
    mark = queue / "state" / "lead_scout_last"
    try:
        if now_ts - float(mark.read_text()) < SCOUT_GAP_S:
            return False
    except (OSError, ValueError):
        pass
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text(str(now_ts))
    import subprocess, sys
    (spawn or subprocess.Popen)([sys.executable, str(Path(__file__).resolve().parent / "lead_scout.py"), "--max", "40", "--scan"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


TEMPLATE = "a11y-audit"   # discovery_strategies.template_of() name for this stager's emails
LOW_BATCH = 8             # per-ticket sends while the template is flagged LOW
FLAG_MAX_AGE = 36 * 3600
DEFAULT_CX_PREFIXES = {"support", "help", "helpdesk", "orders", "customerservice", "customercare", "cs", "care", "service", "customer.service", "customersupport"}


def load_experiment_config(queue: Path) -> dict:
    try:
        return json.loads((Path(queue) / "config" / "outreach-experiment.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def is_cx_queue(email: str, prefixes: set[str] | None = None) -> bool:
    local = (email or "").strip().lower().split("@", 1)[0]
    return local in (prefixes if prefixes is not None else DEFAULT_CX_PREFIXES)


def yield_state(queue: Path, now_ts: float | None = None, template: str = TEMPLATE) -> str:
    """'ZERO', 'LOW' or '' from state/yield-flags.json (written by the brief / discovery_strategies.py yields).
    Stale flags (>36 h) are ignored so an old reading never throttles a recovered template."""
    try:
        data = json.loads((Path(queue) / "state" / "yield-flags.json").read_text())
    except Exception:  # noqa: BLE001
        return ""
    if (now_ts or time.time()) - float(data.get("updated") or 0) > FLAG_MAX_AGE:
        return ""
    for f in data.get("flags") or []:
        if f.get("kind") == "outreach" and f.get("source") == template:
            return str(f.get("state") or "")
    return ""


def stage(queue: Path, home: Path, when=None, dry_run: bool = False, force: bool = False, max_sends: int = 20, log=None) -> dict:
    when = now_et(when)
    out = {"action": "skip", "reason": "", "staged": []}
    if (queue / "state" / "OUTREACH_HALT.flag").exists():
        out["reason"] = "outreach-halted"
        return out
    if any((queue / f).exists() for f in ("PAUSED", "MEETING_PAUSE", "CUTOFF")):
        out["reason"] = "paused"
        return out
    ys = yield_state(queue, when.timestamp())
    out["yield_state"] = ys or "ok"
    exp = load_experiment_config(queue)
    tcfg = (exp.get("templates") or {}).get(TEMPLATE) or {}
    if not force:
        if ys == "ZERO":
            out["reason"] = f"template {TEMPLATE} flagged ZERO in state/yield-flags.json: paused, rotate to another channel"
            return out
        if tcfg and (tcfg.get("paused") or int(tcfg.get("max_daily") or 1) <= 0):
            out["reason"] = f"template {TEMPLATE} paused by config/outreach-experiment.json"
            return out
    # R8 (Nov 23 2026): the scout ran only after the daily-cap check, so once the cap was used (151/150 by
    # evening) no new leads were found and only 14 waited for the 00:00 reset. Scout first, independent of the
    # cap and of an open send ticket, and keep a full day's cap of leads in stock (not just 6).
    allc = candidates(queue, home, when=when)
    cap = outreach_cap.daily_cap(queue)
    if not dry_run:
        try:
            out["scouted"] = bool(maybe_scout(queue, when.timestamp(), have=len(allc), low=max(6, cap)))
        except Exception:  # noqa: BLE001
            pass
    pending = [f for sub in ("ready", "next-queue") for f in (queue / sub).glob(f"T-*-{SLUG}-[0-9][0-9][0-9][0-9]-*")]
    pending += [f for f in home.glob(f"T-*-{SLUG}-[0-9][0-9][0-9][0-9]-*") if not (f / "RESULT.md").exists()]
    if pending:
        out["reason"] = f"open: {pending[0].name}"
        return out
    if ys == "LOW":
        cap = max(1, cap // 2)
        max_sends = min(max_sends, LOW_BATCH)
    if tcfg and not force:
        if tcfg.get("max_daily") is not None:
            cap = min(cap, int(tcfg["max_daily"]))
        if tcfg.get("batch_size") is not None:
            max_sends = min(max_sends, int(tcfg["batch_size"]))
    room = cap - sent_today(queue, when)
    if room <= 0:
        out["reason"] = "daily cap used" + (f" (halved to {cap}: template flagged LOW)" if ys == "LOW" else "")
        return out
    prio = [c for c in allc if c.get("source") in {"priority", "bounce-resend"}]
    if prio:
        # First due priority item is its own ticket so it is the first send after the cap reset, once only.
        cands = prio[:1]
        out["priority"] = cands[0]["to"]
    else:
        cands = allc[: min(max_sends, room)]
    if not cands:
        out["reason"] = "no unsent qualified candidates"
        return out
    import overnight_topup as ot
    spec = ot._spec(
        slug=f"{SLUG}-{when.strftime('%m%d-%H%M')}",
        title="Send authorized accessibility outreach emails (Gmail plugin)",
        purpose="Send the next qualified $1,500 accessibility offers under the standing economic outreach permission.",
        outcome="Receipt-backed sends in sent.tsv and sent-ledger.tsv with Gmail message ids, or written skip reasons.",
        verify="RESULT.md exists; sent.tsv exists; every status=sent row has a message_id that also appears in sent-ledger.tsv",
        estimate=20,
        keys=[f"outreach-send:{when.strftime('%Y%m%d%H%M')}"],
        source="outreach_stager.py",
        extra=task_text(cands, len(cands), when.strftime("%b %d %Y")),
        category="outreach",
        lane="headless",
        model="gpt-6.2-sol",
        area="Revenue",
        value="A",
        score=4.5,
        kind="system",
    )
    staged = ot.stage_specs(queue, [spec], want_minutes=10 ** 6, log=log or (lambda *a: None), dry_run=dry_run, when=when, max_jobs=1)
    for item in staged:
        if not dry_run:
            t = Path(item["folder"]) / "TASK.md"
            t.write_text(t.read_text().replace("TASK_ID", item["id"]))
    out["staged"] = [x["id"] for x in staged]
    out["action"] = "staged" if staged else "none"
    out["reason"] = f"{len(cands)} candidates: " + ", ".join(c["company"] for c in cands)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--max-sends", type=int, default=6)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    import json
    q = Path(a.queue)

    def log(who, ev, detail):
        try:
            with open(q / "events.log", "a", encoding="utf-8") as fh:
                fh.write(f"{now_et():%Y-%m-%d %H:%M:%S} ET\t{who}\t{ev}\t{detail}\n")
        except OSError:
            pass

    res = stage(q, Path.home(), dry_run=a.dry_run, force=a.force, max_sends=a.max_sends, log=log)
    log("watchdog", "outreach-stager", json.dumps(res)[:300])
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
