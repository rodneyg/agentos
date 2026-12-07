#!/usr/bin/env python3
"""Voice transcription name check (Rodney, Dec 4 2026, COS-284).

Rodney often dictates by voice and the transcript garbles names ("Ali" was Person-40). Before any agent uses a spoken
name or term for a send, a booking, an account or a lookup, run this against real records and use the match:

  python3 tools/name_check.py "Ali" ["more names"] [--corpus FILE.json] [--json]

Corpus (local, zero AI): docs/voice-name-aliases.tsv (confirmed corrections), titles in state/upcoming-meetings.json and
MEETINGS.tsv, and any --corpus JSON list of {"name","email","source"} an agent assembled from Gmail, contacts or Slack.
Exit 0 = one confident match (use it, say it back), 3 = several plausible matches (pick from context or check Gmail/
contacts, never guess), 1 = no match (search Gmail/contacts/Slack before using the spoken name). Appends to
state/voice-name-checks.jsonl so hits and misses are logged automatically.
"""
import argparse, difflib, json, os, re, sys, time
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
STOP = {"call", "meeting", "with", "interview", "the", "and", "for", "hold", "in", "person", "tentative", "check", "intro", "chat", "sync",
        "rodney", "Owner", "x", "video", "zoom", "meet", "google", "pause", "mini", "computer", "use", "link", "awaiting", "email", "invite"}


def soundex(w):
    w = re.sub(r"[^a-z]", "", w.lower())
    if not w:
        return ""
    codes = {c: d for d, cs in {"1": "bfpv", "2": "cgjkqsxz", "3": "dt", "4": "l", "5": "mn", "6": "r"}.items() for c in cs}
    out, last = w[0].upper(), codes.get(w[0], "")
    for c in w[1:]:
        d = codes.get(c, "")
        if d and d != last:
            out += d
        if c not in "hw":
            last = d
    return (out + "000")[:4]


def tokens(s):
    return [t for t in re.findall(r"[A-Za-z][A-Za-z'.-]+", s or "") if t.lower() not in STOP and len(t) > 1]


def load_corpus(extra=None):
    rows = []
    af = Q / "docs" / "voice-name-aliases.tsv"
    if af.exists():
        for line in af.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#"):
                f = line.split("\t")
                if len(f) >= 3:
                    rows.append({"name": f[1], "email": f[2], "source": "alias:" + f[0], "alias": f[0]})
    try:
        for m in json.loads((Q / "state" / "upcoming-meetings.json").read_text(encoding="utf-8")).get("meetings", []):
            rows.append({"name": m.get("title", ""), "email": "", "source": "calendar", "titleonly": True})
    except (OSError, ValueError):
        pass
    mf = Q / "MEETINGS.tsv"
    if mf.exists():
        for line in mf.read_text(encoding="utf-8", errors="replace").splitlines():
            f = line.lstrip("# ").split("\t")
            if len(f) >= 3:
                rows.append({"name": f[2], "email": "", "source": "MEETINGS.tsv", "titleonly": True})
    # Dec 4 2026 comms audit: the corpus only knew calendar titles and one alias, so a garbled name had nothing real to
    # match against. Add the people Rodney actually talks to: LinkedIn threads, the email SLA ledger, the relationship index.
    try:
        live = json.loads((Q / "state" / "linkedin-inbox-live.json").read_text(encoding="utf-8"))
        for t in live.get("threads", []):
            if t.get("name") and not t.get("sys"):
                rows.append({"name": t["name"], "email": "", "source": "linkedin-thread"})
    except (OSError, ValueError):
        pass
    for fname, ncol, ecol, src in (("email-reply-sla.tsv", "person", "email", "email-sla"), ("relationship-index.tsv", "name", "email", "relationship-index")):
        try:
            import csv
            with open(Q / fname, encoding="utf-8", errors="replace") as fh:
                for r in csv.DictReader(fh, delimiter="\t"):
                    if (r.get(ncol) or "").strip():
                        rows.append({"name": r[ncol].strip(), "email": (r.get(ecol) or "").strip(), "source": src})
        except (OSError, csv.Error):
            pass
    if extra:
        rows += json.loads(Path(extra).read_text(encoding="utf-8"))
    return rows


TITLE_NAME_RX = re.compile(r"(?:\bwith\b|//|\band\b|,|\bcall\b|\bintro\b|\bmeeting\b|\bchat\b)\s+([A-Z][A-Za-z'.-]{1,20})")


def title_name_flags(title, attendee_emails, corpus=None):
    """Concrete check for calendar and booking paths (Dec 4 2026, the Ali/Person-40 class of miss): every person name in an event
    title must resemble one of the invited emails; otherwise say so. Returns flag strings, [] when everything lines up.
    Flags, never rejects: the caller flags the assumption instead of acting on a garbled name."""
    corpus = corpus if corpus is not None else load_corpus()
    parts = []
    for e in attendee_emails or []:
        parts += [p for p in re.split(r"[^a-z]+", e.split("@")[0].lower()) if len(p) > 1]
        parts += [e.split("@")[-1].split(".")[0].lower()]
    out = []
    for m in TITLE_NAME_RX.finditer(title or ""):
        tok = m.group(1)
        if tok.lower() in STOP or tok.lower() in {"the", "and", "a"}:
            continue
        if any(difflib.SequenceMatcher(None, tok.lower(), p).ratio() >= 0.75 or (soundex(tok) and soundex(tok) == soundex(p)) for p in parts):
            continue
        res = check(tok, corpus)
        cand = next((x for x in res.get("matches", []) if x["name"].lower().split()[0] != tok.lower()), None)
        if cand:
            out.append(f"name_mismatch:{tok}->{cand['name']}")
        else:
            out.append(f"name_unverified:{tok}")
    return out


def score(spoken, cand_tokens):
    best = 0.0
    for s in tokens(spoken) or [spoken]:
        for c in cand_tokens:
            r = difflib.SequenceMatcher(None, s.lower(), c.lower()).ratio()
            if soundex(s) and soundex(s) == soundex(c):
                r = max(r, 0.8)
            best = max(best, r)
    return best


def check(spoken, corpus):
    for r in corpus:
        if r.get("alias", "").lower() == spoken.strip().lower():
            return {"spoken": spoken, "status": "match", "source": "confirmed alias", "matches": [{"name": r["name"], "email": r["email"], "score": 1.0, "source": r["source"]}]}
    cands = {}
    for r in corpus:
        ts = tokens(r["name"])
        if not ts:
            continue
        s = score(spoken, ts)
        if s >= 0.75:
            key = r["name"] if not r.get("titleonly") else " ".join(ts)
            if key not in cands or s > cands[key]["score"]:
                cands[key] = {"name": r["name"], "email": r.get("email", ""), "score": round(s, 2), "source": r["source"]}
    ms = sorted(cands.values(), key=lambda x: -x["score"])
    if not ms:
        return {"spoken": spoken, "status": "none", "matches": [], "next": "search Gmail, contacts and Slack for the real name before using the spoken one"}
    top = [m for m in ms if m["score"] >= ms[0]["score"] - 0.05]
    return {"spoken": spoken, "status": "match" if len(top) == 1 else "ambiguous", "matches": ms[:5]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="+")
    ap.add_argument("--corpus")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-log", action="store_true")
    a = ap.parse_args(argv)
    corpus = load_corpus(a.corpus)
    results = [check(n, corpus) for n in a.names]
    if not a.no_log:
        try:
            lf = Q / "state" / "voice-name-checks.jsonl"
            lf.parent.mkdir(parents=True, exist_ok=True)
            with open(lf, "a", encoding="utf-8") as f:
                for r in results:
                    f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "spoken": r["spoken"], "status": r["status"],
                                        "top": (r["matches"][0]["name"] if r["matches"] else None)}) + "\n")
        except OSError:
            pass
    if a.json:
        print(json.dumps(results, indent=2))
    else:
        for r in results:
            print(f'{r["spoken"]}: {r["status"]}' + "".join(f'\n  {m["name"]} {m.get("email","")} ({m["score"]}, {m["source"]})' for m in r["matches"]) + (f'\n  next: {r["next"]}' if r.get("next") else ""))
    st = {r["status"] for r in results}
    return 3 if "ambiguous" in st else (1 if "none" in st else 0)


if __name__ == "__main__":
    sys.exit(main())
