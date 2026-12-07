#!/usr/bin/env python3
"""Small, strict copy lint shared by outbound send paths.

CLI: presend_lint.py check --channel email --text '...'
Use --reply for X replies and --target-handle when the reply target is known.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter

CHANNELS = {"x", "linkedin", "email", "sms"}
HANDLE_RE = re.compile(r"(?<![\w.@/])@([A-Za-z0-9_]{1,15})(?![\w@])")
NAME_OPENER_RE = re.compile(r"^\s*([A-Z][A-Za-z'’-]{1,30})\s*[,\.]")
GREETING_NAME_RE = re.compile(r"^\s*(?i:hi|hey|hello|hiya|howdy|dear|good\s+(?:morning|afternoon|evening))\s+([A-Z][A-Za-z'’-]{1,30})\b")
# Dec 5 2026: a bare greeting ("Hey,", "Hello,") or a generic one ("Hi there,") is not a name opener. The holiday
# first-contact rule (holiday_greeting.py, Rodney t1422u) requires one, so these must pass.
NOT_NAMES = {"hi", "hey", "hello", "hiya", "howdy", "yo", "thanks", "there", "team", "all", "everyone", "folks", "friends"}


def lint(text: str, channel: str, *, reply: bool = False, target_handle: str = "") -> list[str]:
    channel = channel.lower().strip()
    if channel not in CHANNELS:
        raise ValueError(f"channel must be one of: {', '.join(sorted(CHANNELS))}")
    errors: list[str] = []
    handles = [m.group(1).casefold() for m in HANDLE_RE.finditer(text)]
    dupes = sorted(h for h, count in Counter(handles).items() if count > 1)
    if dupes:
        errors.append("same @handle appears more than once: " + ", ".join("@" + h for h in dupes))
    if channel == "x" and reply:
        target = target_handle.lstrip("@").casefold()
        mentioned = {m.group(1).casefold() for m in HANDLE_RE.finditer(text)}
        if (target and target in mentioned) or (not target and re.match(r"^\s*@", text)):
            errors.append("X reply contains its target handle")
    m = NAME_OPENER_RE.match(text)
    if m and m.group(1).casefold() not in NOT_NAMES:
        errors.append("message opens with a name followed by a comma or period")
    if re.search(r"\bit['’]s\s+Rodney\b", text, re.I):
        errors.append("message contains 'it's Rodney'")
    if "\u2014" in text or "\u2013" in text:
        errors.append("message contains an em or en dash")
    g = GREETING_NAME_RE.match(text)
    if g and g.group(1).casefold() not in NOT_NAMES:
        errors.append("message opens with a greeting plus a name")
    return errors


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--channel", required=True, choices=sorted(CHANNELS))
    c.add_argument("--text", default=None)
    c.add_argument("--text-file")
    c.add_argument("--reply", action="store_true")
    c.add_argument("--target-handle", default="")
    a = p.parse_args(argv)
    if a.text is not None and a.text_file:
        p.error("use --text or --text-file, not both")
    text = open(a.text_file, encoding="utf-8").read() if a.text_file else (a.text if a.text is not None else sys.stdin.read())
    errors = lint(text, a.channel, reply=a.reply, target_handle=a.target_handle)
    for error in errors:
        print("BLOCKED: " + error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
