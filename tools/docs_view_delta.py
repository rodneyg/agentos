#!/usr/bin/env python3
"""Delta between an authoritative Mini record and the text of its Google Doc view.

Prints, in record order, every paragraph of RECORD that is not yet in VIEW (matched on the first 70
normalized characters), each missing run under its "## " section heading. A monitor routine appends this
output to the Google Doc with its Docs connector (the Mini has no Google write path of its own), so the
Doc is a generated view and never a second hand-kept copy. Exit 0 and no output means the view is current.
Also --reverse prints paragraphs found only in the view, to archive before anything is changed.
Usage: docs_view_delta.py RECORD VIEW_TEXT [--reverse] [--min 40]
"""
import argparse, re, sys

DASH = {"\u2014": "-", "\u2013": "-"}


def norm(s):
    for k, v in DASH.items():
        s = s.replace(k, v)
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def paragraphs(text, minlen=40):
    return [p.strip() for p in text.split("\n") if len(p.strip()) > minlen or p.strip().startswith("## ")]


def delta(record_text, view_text, minlen=40):
    have = norm(view_text)
    out, heading, pending_heading = [], "", False
    for p in paragraphs(record_text, minlen):
        if p.startswith("## "):
            heading, pending_heading = p, True
            continue
        if norm(p)[:70] not in have:
            if pending_heading and heading:
                out.append("")
                out.append(heading)
                pending_heading = False
            out.append(p)
    return "\n".join(out).strip("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("record"); ap.add_argument("view"); ap.add_argument("--reverse", action="store_true")
    ap.add_argument("--min", type=int, default=40)
    a = ap.parse_args(argv)
    rec = open(a.record, encoding="utf-8", errors="replace").read()
    view = open(a.view, encoding="utf-8", errors="replace").read()
    text = delta(view, rec, a.min) if a.reverse else delta(rec, view, a.min)
    if text:
        for k, v in DASH.items():
            text = text.replace(k, v)
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
