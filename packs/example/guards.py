"""Pack guards: extra checks on every outbound item, at staging time and again at send time.

Return a list of reasons to block. An empty list means this pack has no objection.
A real pack puts its own rules here (suppression lists, per-domain caps, quiet hours).
"""
import re


def check_outbound(item, pack):
    reasons = []
    if item.get("channel") != "fake-email":
        reasons.append("example pack only allows the fake-email channel")
    if re.search(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b", item.get("body", "")):
        reasons.append("body looks like it contains a phone number")
    return reasons
