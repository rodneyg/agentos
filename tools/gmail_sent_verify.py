#!/usr/bin/env python3
"""Independent Gmail Sent verification (Rodney t1809u, Reflexion evaluator for email).

A message id alone is not proof of a send. For every claimed send this reads the message itself from Gmail
("Show original", raw RFC 822, through the read-only tools/gmail_sent_original.mjs in the isolated agent profile)
and checks it against the claim:
  * the message exists, and it is FROM the owner (catches an inbound reply's id recorded as "sent": T-...48195,
    Dec 1 2026, Person-09's 10:35 AM reply id was logged as Rodney's send and the reply never went out)
  * every claimed recipient is in To/Cc
  * the subject matches (Re:/Fwd: and dashes normalized)
  * the body matches (quoted history and whitespace removed; the claimed body's opening must appear)
Results: verified | mismatch | not-found | unavailable | no-id. Only "verified" counts as sent.
Verified ids are cached in state/gmail-sent-verified.json so each message is read once.

  gmail_sent_verify.py verify --to A --subject S --message-id ID [--body-file F]
  gmail_sent_verify.py audit [--hours 48] [--limit 10] [--dry-run]   recent ledger sends -> verified/mismatch
  gmail_sent_verify.py parse < raw.eml                                 JSON headers + plain body (used by the sender)

Tests and offline runs: GMAIL_SENT_FIXTURE_DIR=DIR reads DIR/<id>.eml instead of Gmail.
"""
from __future__ import annotations

import argparse
import datetime as dt
import email
import email.policy
import email.utils
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))
TOOLS = Path(__file__).resolve().parent
NODE = os.environ.get("NODE_BIN") or ("/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else "node")
OWNER = {a.strip().lower() for a in (os.environ.get("GMAIL_OWNER_EMAIL") or "owner@example.com").split(",") if a.strip()}
MSG_ID = re.compile(r"^[0-9a-f]{12,20}$")
EMAIL_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
INVALID_STATUS = "invalid-not-in-sent"
SEND_WINDOW_S = 2 * 3600   # a recorded send time and the Gmail Date must agree this closely   # ledger/index status for a send record Gmail contradicts


def _queue(q=None) -> Path:
    return Path(q) if q else QUEUE


def _now() -> str:
    return dt.datetime.now(ET).strftime("%Y-%m-%d %H:%M ET")


def norm_subject(s: str) -> str:
    s = (s or "").replace("\u2014", "-").replace("\u2013", "-")
    s = re.sub(r"^\s*((re|fwd?|fw|aw)\s*:\s*)+", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip().casefold()


def _strip_quoted(text: str) -> str:
    out = []
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        if re.match(r"^\s*On .{4,200}wrote:\s*$", line) or re.match(r"^-{2,}\s*Original Message", line, re.I) \
                or re.match(r"^\s*From: .+", line) and out:
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out)


def norm_body(text: str) -> str:
    t = _strip_quoted(text or "").replace("\u2014", "-").replace("\u2013", "-").replace("\u00a0", " ")
    t = re.sub(r"[\u2018\u2019]", "'", t)
    t = re.sub(r"[\u201c\u201d]", '"', t)
    return re.sub(r"\s+", " ", t).strip().casefold()


def body_matches(expected: str, actual: str) -> bool:
    ne, na = norm_body(expected), norm_body(actual)
    if not ne:
        return True
    if not na:
        return False
    head = ne[:160]
    if head in na:
        return True
    return SequenceMatcher(None, ne[:400], na[: max(400, len(ne[:400]) + 40)]).ratio() >= 0.9


def parse_original(raw: str) -> dict:
    msg = email.message_from_string(raw or "", policy=email.policy.default)
    def addrs(*names):
        vals = []
        for n in names:
            vals += msg.get_all(n) or []
        return [a.lower() for _, a in email.utils.getaddresses([str(v) for v in vals]) if a]
    body = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            body = part.get_content()
            if part.get_content_type() == "text/html":
                body = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", body))
    except Exception:  # noqa: BLE001 - malformed MIME: fall back to the raw payload text
        body = str(msg.get_payload() or "")
    frm = addrs("From")
    return {"from": frm[0] if frm else "", "to": addrs("To"), "cc": addrs("Cc", "Bcc"),
            "subject": str(msg.get("Subject") or ""), "date": str(msg.get("Date") or ""), "body": body}


def fetch_originals(ids: list[str], queue=None, timeout: int = 150) -> dict:
    """{id: raw | None} plus "_error" when Gmail could not be read at all (then nothing is decided)."""
    ids = [i for i in dict.fromkeys(ids) if MSG_ID.match(i or "")]
    fx = os.environ.get("GMAIL_SENT_FIXTURE_DIR")
    if fx:
        return {i: (Path(fx, f"{i}.eml").read_text(encoding="utf-8") if Path(fx, f"{i}.eml").exists() else None) for i in ids}
    if not ids:
        return {}
    if os.environ.get("AQ_TEST_OFFLINE") or os.environ.get("AQ_TEST_NO_NETWORK"):
        return {"_error": "offline test mode"}
    rq = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    rq.write(json.dumps({"ids": ids})); rq.close()
    outp = rq.name + ".out"
    try:
        subprocess.run([NODE, str(TOOLS / "gmail_sent_original.mjs"), rq.name, outp], capture_output=True, text=True,
                       timeout=timeout, check=False)
        data = json.loads(Path(outp).read_text(encoding="utf-8")) if Path(outp).exists() else {}
    except Exception as exc:  # noqa: BLE001
        return {"_error": f"gmail read failed: {type(exc).__name__}"}
    finally:
        for p in (rq.name, outp):
            try:
                os.unlink(p)
            except OSError:
                pass
    if not data.get("ok"):
        return {"_error": str(data.get("error") or "gmail read failed")[:160]}
    res = data.get("results") or {}
    return {i: ((res.get(i) or {}).get("raw") if (res.get(i) or {}).get("ok") else None) for i in ids if i in res}


def _cache_path(queue=None) -> Path:
    return _queue(queue) / "state" / "gmail-sent-verified.json"


def load_cache(queue=None) -> dict:
    """{message_id: facts}. Facts are what Gmail says about the message, never a verdict on a claim, so one bad
    claim cannot poison the record for a later, correct one."""
    try:
        d = json.loads(_cache_path(queue).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict, queue=None) -> None:
    p = _cache_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def _facts(parsed: dict | None) -> dict:
    if parsed is None:
        return {"missing": True, "read_at": _now()}
    return {"from": parsed["from"], "to": parsed["to"], "cc": parsed["cc"], "subject": parsed["subject"],
            "date": parsed["date"], "body_norm": norm_body(parsed["body"])[:1500], "read_at": _now()}


def _msg_time(facts: dict):
    try:
        return email.utils.parsedate_to_datetime(facts.get("date") or "").astimezone(ET)
    except (TypeError, ValueError, IndexError):
        return None


def judge(claim: dict, facts: dict | None) -> dict:
    """Pure check of one claimed send against what Gmail holds for that message id."""
    mid = claim.get("message_id") or ""
    if not facts or facts.get("missing"):
        return {"state": "not-found", "message_id": mid, "reasons": [f"Gmail has no message {mid}"]}
    reasons, inbound = [], False
    if facts["from"] not in OWNER:
        inbound = True
        reasons.append(f"message {mid} is from {facts['from'] or '?'}, not the owner (an inbound id recorded as a send)")
    want = [a.lower() for a in EMAIL_RE.findall(claim.get("to") or "")]
    have = set(facts["to"]) | set(facts["cc"])
    missing = [a for a in want if a not in have]
    if missing:
        reasons.append(f"recipient(s) {', '.join(missing)} not on message {mid} (To/Cc: {', '.join(sorted(have)) or 'none'})")
    cs, fs = norm_subject(claim.get("subject") or ""), norm_subject(facts["subject"])
    if cs and cs != fs and SequenceMatcher(None, cs, fs).ratio() < 0.9:
        reasons.append(f"subject {facts['subject']!r} does not match claimed {claim['subject']!r}")
    if claim.get("body") and not body_matches(claim["body"], facts.get("body_norm") or ""):
        reasons.append(f"body of message {mid} does not match the claimed body")
    when, sent_at = _msg_time(facts), claim.get("sent_at")
    if when and isinstance(sent_at, dt.datetime) and abs((when - sent_at).total_seconds()) > SEND_WINDOW_S:
        reasons.append(f"message {mid} is dated {when:%Y-%m-%d %H:%M} ET, more than 2 h from the claimed send {sent_at:%Y-%m-%d %H:%M} ET")
    ev = {k: facts[k] for k in ("from", "to", "cc", "subject", "date")}
    return {"state": "mismatch" if reasons else "verified", "message_id": mid, "reasons": reasons, "evidence": ev,
            "inbound_id": inbound}


def search_sent(q: str, timeout: int = 150) -> dict:
    """Read-only Gmail search through the sender's reader (rows carry thread id and last-message id)."""
    fx = os.environ.get("GMAIL_SENT_FIXTURE_DIR")
    if fx:
        p = Path(fx, "search.json")
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        return {"ok": True, "rows": data.get(q, [])}
    if os.environ.get("AQ_TEST_OFFLINE") or os.environ.get("AQ_TEST_NO_NETWORK"):
        return {"ok": False, "error": "offline test mode"}
    try:
        p = subprocess.run([NODE, str(TOOLS / "gmail_web_send.mjs")], input=json.dumps({"mode": "search", "q": q}),
                           capture_output=True, text=True, timeout=timeout, check=False)
        return json.loads((p.stdout or "").strip().splitlines()[-1])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"gmail search failed: {type(exc).__name__}"}


def _facts_for(ids: list[str], cache: dict, queue=None) -> str:
    need = [i for i in dict.fromkeys(ids) if MSG_ID.match(i or "") and i not in cache]
    if not need:
        return ""
    for k in range(0, len(need), 12):   # the reader handles 12 ids per browser session
        chunk = need[k:k + 12]
        raws = fetch_originals(chunk, queue)
        if raws.get("_error"):
            return raws["_error"]
        for i in chunk:
            if i not in raws:   # not answered: unknown, not missing
                continue
            raw = raws.get(i)
            cache[i] = _facts(parse_original(raw) if raw else None)
    return "" if all(i in cache for i in need) else "Gmail did not answer for every id"


def _resolve(claim: dict, cache: dict, queue=None) -> dict | None:
    """The recorded id is wrong (a draft id, the thread id, or the other side's reply). Look for the real sent
    message: the recorded thread's first message, then the latest message of each Sent conversation with this
    recipient and subject. A match must pass the same checks, including the date window."""
    cands = [claim.get("thread_id") or ""]
    to1 = (EMAIL_RE.findall(claim.get("to") or "") or [""])[0]
    core = norm_subject(claim.get("subject") or "")[:80].replace('"', "")
    if to1 and core:
        res = search_sent(f'in:sent to:{to1} subject:"{core}"')
        for r in (res.get("rows") or [])[:6]:
            cands += [r.get("message_id") or "", r.get("thread_id") or ""]
    cands = [c for c in dict.fromkeys(cands) if MSG_ID.match(c or "") and c != claim.get("message_id")]
    if _facts_for(cands, cache, queue):
        return None
    for c in cands:
        r = judge(dict(claim, message_id=c), cache.get(c))
        if r["state"] == "verified":
            r["corrected_from"] = claim.get("message_id") or ""
            return r
    return None


def verify_many(claims: list[dict], queue=None, use_cache: bool = True, resolve: bool = True) -> list[dict]:
    """claims: [{to, subject, message_id, body?, thread_id?, sent_at?(datetime)}] -> one result per claim.
    verified      Gmail holds this send (possibly under a corrected id; see corrected_from)
    mismatch      Gmail contradicts the claim; inbound_id=True when the id is the other side's message
    not-found     no such message and no matching real send found
    unavailable   Gmail could not be read; nothing is decided
    no-id         nothing to check"""
    cache = load_cache(queue) if use_cache else {}
    out = []
    for c in claims:
        mid = (c.get("message_id") or "").strip().lower()
        c["message_id"] = mid
        if not MSG_ID.match(mid):
            r = {"state": "no-id", "message_id": mid, "reasons": ["no Gmail message id (a draft id or a claim is not a send)"]}
            if resolve and c.get("to") and c.get("subject"):
                fixed = _resolve(c, cache, queue)
                r = fixed or r
            out.append(r)
            continue
        err = _facts_for([mid], cache, queue)
        if err:
            out.append({"state": "unavailable", "message_id": mid, "reasons": [f"Gmail Sent unreadable: {err}"]})
            continue
        r = judge(c, cache.get(mid))
        if r["state"] != "verified" and resolve:
            fixed = _resolve(c, cache, queue)
            if fixed:
                r = fixed
        r["checked_at"] = _now()
        out.append(r)
    if use_cache:
        _save_cache(cache, queue)
    return out


def verify(to: str, subject: str, message_id: str, body: str = "", queue=None, thread_id: str = "", sent_at=None) -> dict:
    return verify_many([{"to": to, "subject": subject, "message_id": message_id, "body": body, "thread_id": thread_id,
                         "sent_at": sent_at}], queue)[0]


# ---- ledger audit: every recorded send is checked against Gmail; contradicted records stop counting -----------

def _tsv(path: Path) -> tuple[list[str], list[dict]]:
    import csv
    if not path.exists():
        return [], []
    with path.open(newline="", encoding="utf-8") as f:
        r = csv.DictReader(f, delimiter="\t")
        return list(r.fieldnames or []), list(r)


def _write_tsv(path: Path, fields: list[str], rows: list[dict]) -> None:
    import csv
    tmp = path.with_suffix(path.suffix + ".t1809u.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, delimiter="\t", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _parse_et(s: str):
    s = (s or "").replace(" ET", "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(s[:19 if fmt.endswith('%S') else 16], fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def task_send_claims(tid: str, queue=None, since: dt.datetime | None = None) -> list[dict]:
    """Ledger/index rows that record a send for this task (what a task's completion rests on)."""
    q = _queue(queue)
    seen, out = set(), []
    for name in ("sent-ledger.tsv", "gmail-sent-index.tsv"):
        for r in _tsv(q / name)[1]:
            if (r.get("task") or "").strip() != tid or (r.get("status") or "").strip().lower() != "sent":
                continue
            when = _parse_et(r.get("sent_at_et") or "")
            if since and when and when < since:
                continue
            mid = (r.get("gmail_message_id") or "").strip()
            key = (mid, (r.get("to_norm") or r.get("to") or "").lower())
            if key in seen:
                continue
            seen.add(key)
            out.append({"to": r.get("to") or r.get("to_norm") or "", "subject": r.get("subject") or "", "message_id": mid,
                        "source": name})
    return out


def _audit_state_path(queue=None) -> Path:
    return _queue(queue) / "state" / "gmail-sent-audit.json"


def audit(queue=None, hours: float = 48, limit: int = 10, dry_run: bool = False) -> dict:
    """Verify recent ledger sends against Gmail. Only a positive contradiction (the recorded id is the other side's
    message and no real send exists) is re-marked INVALID_STATUS (backup kept) so it stops counting as a send.
    A send recorded under a wrong id but present in Gmail stays sent: un-marking it would invite a duplicate."""
    q = _queue(queue)
    st = {}
    try:
        st = json.loads(_audit_state_path(q).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    done = st.setdefault("decided", {})
    cutoff = dt.datetime.now(ET) - dt.timedelta(hours=hours)
    todo = []
    for r in _tsv(q / "sent-ledger.tsv")[1]:
        if (r.get("status") or "").strip().lower() != "sent":
            continue
        when = _parse_et(r.get("sent_at_et") or "")
        mid = (r.get("gmail_message_id") or "").strip().lower()
        if not when or when < cutoff or not MSG_ID.match(mid) or done.get(mid) in ("verified", "corrected", "invalid"):
            continue
        todo.append({"to": r.get("to") or r.get("to_norm") or "", "subject": r.get("subject") or "", "message_id": mid,
                     "thread_id": (r.get("thread_id") or "").strip().lower(), "sent_at": when, "task": r.get("task") or ""})
    todo = todo[:limit]
    res = verify_many([dict(t) for t in todo], q) if todo else []
    out = {"checked": len(res), "verified": 0, "corrected": [], "unavailable": 0, "invalid": [], "unconfirmed": [], "marked": 0}
    for t, r in zip(todo, res):
        if r["state"] == "verified":
            key = "corrected" if r.get("corrected_from") else "verified"
            if key == "corrected":
                out["corrected"].append({"task": t["task"], "to": t["to"], "recorded": t["message_id"], "real": r["message_id"]})
            else:
                out["verified"] += 1
            done[t["message_id"]] = key
        elif r["state"] == "unavailable":
            out["unavailable"] += 1
        elif r["state"] == "mismatch" and r.get("inbound_id"):
            out["invalid"].append({"task": t["task"], "to": t["to"], "message_id": t["message_id"], "reasons": r["reasons"]})
            done[t["message_id"]] = "invalid"
        else:
            out["unconfirmed"].append({"task": t["task"], "to": t["to"], "message_id": t["message_id"], "reasons": r["reasons"]})
            done[t["message_id"]] = "unconfirmed"
    if out["invalid"] and not dry_run:
        out["marked"] = mark_invalid(q, {b["message_id"] for b in out["invalid"]})
        try:
            sys.path.insert(0, str(TOOLS))
            import postmortem
            for b in out["invalid"]:
                postmortem.bump_metric("sends_unverified", key=f"gmail:{b['message_id']}", detail=f"{b['task']} {b['to']}", queue=q)
        except Exception:  # noqa: BLE001
            pass
    st["last_run"] = _now()
    st["last"] = {k: (v if isinstance(v, int) else len(v)) for k, v in out.items()}
    if not dry_run:
        p = _audit_state_path(q)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(st, indent=1, sort_keys=True), encoding="utf-8")
    return out


def mark_invalid(queue, mids: set[str]) -> int:
    q = _queue(queue)
    n = 0
    stamp = dt.datetime.now(ET).strftime("%Y%m%d-%H%M")
    for name in ("sent-ledger.tsv", "gmail-sent-index.tsv"):
        p = q / name
        fields, rows = _tsv(p)
        hit = False
        for r in rows:
            if (r.get("gmail_message_id") or "").strip().lower() in mids and (r.get("status") or "") == "sent":
                r["status"] = INVALID_STATUS
                hit = True
                n += 1
        if hit:
            (q / f"{name}.bak-{stamp}-t1809u-verify").write_bytes(p.read_bytes())
            _write_tsv(p, fields, rows)
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--to", required=True)
    v.add_argument("--subject", default="")
    v.add_argument("--message-id", required=True)
    v.add_argument("--body-file", default="")
    a = sub.add_parser("audit")
    a.add_argument("--hours", type=float, default=48)
    a.add_argument("--limit", type=int, default=10)
    a.add_argument("--dry-run", action="store_true")
    sub.add_parser("parse")
    sub.add_parser("dupcheck")   # stdin {"raw":..., "body":...} -> {"from_owner", "body_match"} (sender pre-send check)
    for p in (v, a):
        p.add_argument("--queue", default=str(QUEUE))
    args = ap.parse_args(argv)
    if args.cmd == "dupcheck":
        req = json.loads(sys.stdin.read() or "{}")
        pr = parse_original(req.get("raw") or "")
        print(json.dumps({"from": pr["from"], "from_owner": pr["from"] in OWNER,
                          "body_match": bool(req.get("body")) and body_matches(req.get("body") or "", pr["body"])}))
        return 0
    if args.cmd == "parse":
        print(json.dumps(parse_original(sys.stdin.read())))
        return 0
    if args.cmd == "verify":
        body = Path(args.body_file).read_text(encoding="utf-8") if args.body_file else ""
        r = verify(args.to, args.subject, args.message_id, body, args.queue)
        print(json.dumps(r, indent=1))
        return 0 if r["state"] == "verified" else 1
    r = audit(args.queue, args.hours, args.limit, args.dry_run)
    print(json.dumps(r, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
