#!/usr/bin/env python3
"""Privacy guard (Rodney t1152u): never reveal his street address or personal phone in outgoing mail or forms
unless it is required, and then only after he has been asked. Whitelisted strings may pass.

  privacy_guard.find_pii(text, whitelist=None) -> list of reasons (empty means clean)
  privacy_guard.log_form_use(kind, where, why)  -> records an address/phone entered because a form required it
CLI: privacy_guard.py check FILE   (exit 0 clean, 7 blocked)
Whitelist: config/privacy_whitelist.txt, one literal string per line (a line starting with # is a comment).
The guard blocks personal data only; it does not require any footer element."""
import os
import re
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
Q = Path(os.environ.get("AQ_ROOT") or TOOLS.parent)

# Known personal strings (kept as fragments so this file is not itself a leak of a full line).
KNOWN = [r"123\s+Example\s+Street", r"\bExample\s+Street", r"555[\s.\-)]*010[\s.\-]*0103", r"\b00000\b",
         r"\bExample\s+Avenue\b", r"\b00001\b"]
STREET_SUFFIX = (r"(?:st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|ln|lane|way|ct|court|pl|place|pkwy|parkway|"
                 r"hwy|highway|ter|terrace|cir|circle)")
STREET_RE = re.compile(r"\b\d{1,6}\s+(?:[NSEW]\.?\s+|(?:North|South|East|West)\s+)?(?:[A-Z][\w.'-]*\s+){1,4}"
                       + STREET_SUFFIX + r"\b\.?(?:,?\s*(?:#|apt|suite|ste|unit)\s*\w+)?", re.I)
ZIPLINE_RE = re.compile(r"\b[A-Z][A-Za-z .'-]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")
PHONE_RE = re.compile(r"(?<![\w/.-])(?:\+?1[\s.\-]?)?\(?\b[2-9]\d{2}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b(?![\w-])")
POBOX_RE = re.compile(r"\b(?:P\.?\s*O\.?\s+Box|PMB)\s+\d+", re.I)


def whitelist(path=None):
    p = Path(path) if path else Q / "config" / "privacy_whitelist.txt"
    try:
        return [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    except OSError:
        return []


def find_pii(text: str, wl=None) -> list[str]:
    text = text or ""
    wl = whitelist() if wl is None else list(wl)
    scrub = text
    for w in wl:
        scrub = scrub.replace(w, " ")
    hits = []
    for pat in KNOWN:
        if re.search(pat, scrub, re.I):
            hits.append("known personal detail")
            break
    if STREET_RE.search(scrub):
        hits.append("street address")
    if POBOX_RE.search(scrub) and not wl:
        hits.append("mailbox address")
    if PHONE_RE.search(scrub):
        hits.append("phone number")
    if ZIPLINE_RE.search(scrub) and re.search(r"\b\d{5}\b", scrub):
        # city, ST ZIP on its own line is the tail of a postal address
        for line in scrub.splitlines():
            if ZIPLINE_RE.fullmatch(line.strip()):
                hits.append("postal city/state/zip line")
                break
    return sorted(set(hits))


def log_form_use(kind: str, where: str, why: str, path=None):
    p = Path(path) if path else Q / "state" / "personal-detail-use.tsv"
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a", encoding="utf-8") as fh:
        if new:
            fh.write("at_et\tkind\twhere\twhy_required\n")
        fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} ET\t{kind}\t{where}\t{why}\n")


def main(argv):
    if len(argv) >= 3 and argv[1] == "check":
        hits = find_pii(Path(argv[2]).read_text(encoding="utf-8", errors="replace"))
        if hits:
            print("privacy-blocked: " + "; ".join(hits), file=sys.stderr)
            return 7
        print("ok")
        return 0
    if len(argv) >= 5 and argv[1] == "log-form":
        log_form_use(argv[2], argv[3], argv[4])
        print("logged")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
