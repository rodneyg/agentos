#!/usr/bin/env python3
"""voice_lint.py: pre-send lint for anything sent as Rodney (X, LinkedIn, email, SMS/iMessage).

Rodney, Dec 5 2026, 7:29-7:33 AM ET: "stop coming across perfect and weird ... save this as a rule and it
needs to never happen again." Rules live in rules/HUMAN_VOICE_RULE.md and rules/VOICE_AND_SIDE_TALK_RULE.md.
Last night's 11 X replies were stored as "@name @name", a LinkedIn reply opened "Doing well, Ryan." and a text
opened "Ty, it's Rodney. Good to hear from you, brother. How you been?".

What blocks (exit 19, reason on stderr/stdout, senders must not send):
  double-handle        the same @handle twice in one post
  reply-target-handle  X reply: the reply target's @handle anywhere in the text (the reply auto-mention adds it),
                       or any leading @mention at all when the target is unknown
  name-comma-opener    "Ty, it's ..." / "Doing well, Ryan." / "Thanks, Ryan." (name used as a comma opener or closer)
  greeting-name        "Hey Ryan," / "Good morning Ryan" openers (X, LinkedIn, SMS, iMessage: block;
                       email: warning unless VOICE_LINT_STRICT_SALUTATION=1, because the holiday fresh-thread
                       format in presend_gate.py still requires "Hey [name],")
  self-intro           "it's Rodney", "this is Rodney", "Rodney here"
  em-dash              em dash or en dash anywhere (rules/NO_EM_DASH_RULE.md)
  stiff-phrase         delve, "I hope this finds you well", "circling back", "touch base" and similar
  robotic-opener       "Certainly!", "Absolutely!", "Thank you for reaching out" style first sentences
Warnings (printed, do not block): choppy-sentences (three short sentences in a row on a short channel).

Python:
    import voice_lint
    r = voice_lint.lint(text, channel="x-reply", reply_to=["@someone"], to_name="Ryan", subject="")
    r.ok / r.errors / r.warnings / r.reason()
    ok, reason = voice_lint.check_send(text, kind="linkedin_dm")
CLI:
    voice_lint.py check --channel x-reply --reply-to @someone --text "..."   (or --text-file F, or stdin)
    voice_lint.py selftest
Exit: 0 clean (warnings go to stderr), 19 blocked, 2 usage error. No bypass flag exists on purpose.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

EXIT_BLOCK = 19
CHANNELS = ("x-post", "x-reply", "x-dm", "linkedin", "email", "sms", "imessage", "public")
SHORT_CHANNELS = {"x-post", "x-reply", "x-dm", "linkedin", "sms", "imessage", "public"}

# policy.py action kinds and free-form channel names -> lint channel
KIND_TO_CHANNEL = {
    "email": "email", "outreach": "email", "contact_form": "email",
    "linkedin": "linkedin", "linkedin_dm": "linkedin", "linkedin_comment": "linkedin", "linkedin_post": "linkedin",
    "dm": "linkedin",
    "x_post": "x-post", "x_reply": "x-reply", "x_dm": "x-dm",
    "reddit_post": "public", "public_post": "public", "post": "public",
    "sms": "sms", "text": "sms", "imessage": "imessage",
}
ALIASES = {"x": "x-post", "twitter": "x-post", "tweet": "x-post", "x_post": "x-post", "x_reply": "x-reply",
           "x_dm": "x-dm", "reply": "x-reply", "gmail": "email", "text": "sms", "linkedin_dm": "linkedin"}


def channel_for(kind: str = "", channel: str = "") -> str:
    """Map a policy kind (and optional channel hint) to a lint channel; unknown becomes 'public' (strictest)."""
    k = (kind or "").strip().lower().replace("-", "_")
    if k in KIND_TO_CHANNEL:
        return KIND_TO_CHANNEL[k]
    c = (channel or "").strip().lower().replace("_", "-")
    c = ALIASES.get(c, c)
    return c if c in CHANNELS else "public"


# ---------------------------------------------------------------- patterns
DASH_RE = re.compile("[\u2014\u2013\u2015\u2212]")
HANDLE_RE = re.compile(r"(?<![\w.@/])@([A-Za-z0-9_]{1,15})(?![\w@])")
SELF_INTRO_RE = re.compile(r"\b(?:it['\u2019]?s|it is|this is)\s+rodney\b(?!['\u2019]s)|\brodney here\b", re.I)

STIFF = [
    (r"\bdelv(?:e|es|ed|ing)\b", "delve"),
    (r"\btapestry\b", "tapestry"),
    (r"\bi hope (?:this|that) (?:email|message|note|finds|reaches)", "I hope this finds you well"),
    (r"\bi hope you(?:['\u2019]re| are) (?:doing )?(?:well|great|good)(?: today)?(?: and| ,|\.|!|$)", "I hope you're doing well"),
    (r"\bcircl(?:e|ing) back\b", "circling back"),
    (r"\btouch(?:ing)? base\b", "touch base"),
    (r"\bper my (?:last|previous) (?:email|message)\b", "per my last email"),
    (r"\bat your earliest convenience\b", "at your earliest convenience"),
    (r"\bi (?:wanted|just wanted) to reach out\b", "I wanted to reach out"),
    (r"\bi['\u2019]?m reaching out (?:to|because|regarding)\b", "I'm reaching out"),
    (r"\bi am writing to\b", "I am writing to"),
    (r"\bi trust (?:this|you)\b", "I trust this finds you"),
    (r"\bit was a pleasure (?:to )?(?:connect|meet|speak|chat|talk)", "it was a pleasure"),
    (r"\bi['\u2019]?d be remiss\b", "I'd be remiss"),
    (r"\bgame[- ]changer\b", "game-changer"),
    (r"\bin today['\u2019]?s (?:fast[- ]paced|digital|ever[- ]changing)\b", "in today's fast-paced"),
    (r"\bnavigat(?:e|ing) the (?:landscape|complexities)\b", "navigate the landscape"),
    (r"\bas an ai\b", "as an AI"),
    (r"\bi hope this helps\b", "I hope this helps"),
    (r"\bfeel free to (?:reach out|contact)\b", "feel free to reach out"),
    (r"\bdon['\u2019]?t hesitate to\b", "don't hesitate to"),
]
STIFF_RE = [(re.compile(p, re.I), label) for p, label in STIFF]

ROBOTIC_OPENER_RE = re.compile(
    r"^\W*(?:certainly|absolutely|of course|great question|thank you (?:so much )?for (?:reaching out|your (?:message|email|note|interest|time))|"
    r"thanks for reaching out|i appreciate you reaching out|i hope you(?:['\u2019]re| are) doing well|"
    r"i hope this (?:email|message|note))\b", re.I)

GREETING_NAME_RE = re.compile(
    r"^\W*(?i:hi|hey|hello|hiya|howdy|yo|greetings|dear|good (?:morning|afternoon|evening)|happy (?:holidays|monday|friday|new year))"
    r"\b[ \t,]+([A-Z][A-Za-z'\u2019-]{1,20})\b")
GREETING_GENERIC = {"there", "team", "all", "everyone", "folks", "guys", "y'all", "friend", "friends", "man", "bro",
                    "brother", "dude", "buddy", "boss"}
GREETING_SKIP_RE = re.compile(r"\b(?:team|crew|folks|everyone|everybody|all|there)\b", re.I)

# First-token stoplist for the name-comma opener heuristic (words that are not names).
NOT_NAMES = set("""
thanks thank sure yes yeah yep yup no nope ok okay well so also anyway anyways cool nice great good sorry congrats
right look honestly basically actually still plus again first second third finally however meanwhile today tomorrow
tonight yesterday monday tuesday wednesday thursday friday saturday sunday january february march april may june july
august september october november december hey hi hello absolutely definitely totally exactly apparently unfortunately
fortunately personally generally quickly quick fyi btw update news mine same hmm wow lol haha oh ah um and but or if
when while since because though although as for to in on at by with from what where who why how that this these those
here there then now maybe perhaps probably please welcome congratulations happy hope love like just not never always
yes sir ma nothing something everything anything one two three another any some most many much more less
docker notion linear slack tailscale tmux github gitlab openai claude codex gemini grok safari chrome apple google
vercel stripe twilio mac macos ios android linux python node react swift cursor gmail linkedin instagram youtube
reddit discord telegram whatsapp imessage launchd cron git npm brew postgres neon supabase
""".split())
# After the comma, a clause that continues like speech (so "Tailscale, tmux, and ..." is not an opener).
CONTINUE_RE = re.compile(
    r"^(?:i|i['\u2019]m|i['\u2019]ll|i['\u2019]ve|i['\u2019]d|it['\u2019]s|it|its|good|great|nice|thanks|thank|how|hope|hey|just|"
    r"sorry|congrats|yeah|sure|appreciate|happy|glad|wow|man|you|you['\u2019]re|we|let|that|that['\u2019]s|this|what|where|when|"
    r"can|could|would|do|did|are|is|was|were|no|yes|ok|okay|saw|got|heard|looks|sounds|makes|loved|love|really|totally|"
    r"definitely|absolutely|so|thx|ty|my|your|me|the)\b", re.I)
TAIL_NAME_RE = re.compile(r"^[^.!?\n]{2,60},[ \t]+([A-Z][a-z]{1,14})[ \t]*[.!?]")
HEAD_NAME_RE = re.compile(r"^\W*([A-Z][a-z]{1,14}(?:[ \t][A-Z][a-z]{1,14})?),[ \t]+(\S.*)$")


class Result(object):
    def __init__(self):
        self.errors = []
        self.warnings = []

    @property
    def ok(self):
        return not self.errors

    def reason(self):
        if self.ok:
            return ""
        return "voice-lint blocked: " + "; ".join("[%s] %s" % (c, m) for c, m in self.errors)

    def as_dict(self):
        return {"ok": self.ok, "errors": [{"code": c, "message": m} for c, m in self.errors],
                "warnings": [{"code": c, "message": m} for c, m in self.warnings]}


def _norm(text):
    return (text or "").replace("\u2019", "'").replace("\u2018", "'")


def _sentences(text):
    flat = re.sub(r"\s+", " ", text.strip())
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", flat) if s.strip()]


def _first_line(text):
    for ln in text.splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _handles(text):
    return [m.group(1).lower() for m in HANDLE_RE.finditer(text)]


def lint(text, channel="public", reply_to=None, to_name=None, subject=""):
    """Lint one outgoing message. channel is one of CHANNELS (see channel_for). Never raises on odd input."""
    res = Result()
    channel = channel if channel in CHANNELS else channel_for(channel=channel)
    body = _norm(text if text is not None else "")
    subj = _norm(subject or "")
    full = (subj + "\n" + body) if subj else body
    if isinstance(reply_to, str):
        reply_to = [reply_to]
    targets = [str(h).strip().lstrip("@").lower() for h in (reply_to or []) if str(h).strip()]
    first_name = (to_name or "").strip().split(" ")[0] if to_name else ""

    # 1. dashes
    if DASH_RE.search(full):
        res.errors.append(("em-dash", "em or en dash in the copy (use a comma, period or hyphen)"))

    # 2. @handles
    handles = _handles(body)
    seen = {}
    for h in handles:
        seen[h] = seen.get(h, 0) + 1
    for h, n in sorted(seen.items()):
        if n > 1:
            res.errors.append(("double-handle", "@%s appears %d times in one post" % (h, n)))
    if channel == "x-reply":
        for t in targets:
            if t in seen:
                res.errors.append(("reply-target-handle", "reply target @%s is in the text; the reply auto-mention already adds it" % t))
        lead = re.match(r"^\s*@([A-Za-z0-9_]{1,15})\b", body)
        if lead and not any(c == "reply-target-handle" for c, _ in res.errors):
            res.errors.append(("reply-target-handle", "reply starts with @%s; the reply auto-mention adds the target, never type it" % lead.group(1)))

    # 3. self-intro
    m = SELF_INTRO_RE.search(body)
    if m:
        res.errors.append(("self-intro", "self-intro %r; he never introduces himself to people who have his number or thread" % m.group(0)))

    # 4. stiff phrases and robotic opener
    seen_labels = set()
    for rx, label in STIFF_RE:
        if rx.search(full) and label not in seen_labels:
            seen_labels.add(label)
            res.errors.append(("stiff-phrase", "AI-sounding phrase: %s" % label))
    first_sentence = (_sentences(body) or [""])[0]
    if ROBOTIC_OPENER_RE.search(first_sentence):
        res.errors.append(("robotic-opener", "robotic opener %r" % first_sentence[:50]))

    # 5. name-comma openers and greeting-plus-name
    line1 = _first_line(body)
    flat_first = (_sentences(body) or [""])[0]
    name_hit = ""
    mh = HEAD_NAME_RE.match(line1)
    if mh:
        tok = mh.group(1)
        first_tok = tok.split(" ")[0].lower()
        rest = mh.group(2)
        if first_name and tok.split(" ")[0].lower() == first_name.lower():
            name_hit = "%s, ..." % tok
        elif first_tok not in NOT_NAMES and CONTINUE_RE.match(rest):
            name_hit = "%s, ..." % tok
    if not name_hit:
        mt = TAIL_NAME_RE.match(flat_first + " ") if flat_first else None
        if mt:
            tok = mt.group(1)
            wc = len(flat_first.split())
            if tok.lower() not in NOT_NAMES and (wc <= 9 or (first_name and tok.lower() == first_name.lower())):
                name_hit = "... , %s." % tok
    if name_hit:
        res.errors.append(("name-comma-opener", "name-comma opener (%s); just say the thing, no name tag" % name_hit))
    mg = GREETING_NAME_RE.match(line1)
    if mg:
        nm = mg.group(1)
        generic = nm.lower() in GREETING_GENERIC or bool(GREETING_SKIP_RE.search(line1))
        if not generic:
            msg = "greeting-plus-name opener (%r); skip it and start with the point" % line1[:40]
            strict = channel != "email" or os.environ.get("VOICE_LINT_STRICT_SALUTATION") == "1"
            (res.errors if strict else res.warnings).append(("greeting-name", msg))

    # 6. choppy (warning only)
    if channel in SHORT_CHANNELS:
        sents = _sentences(body)
        if len(sents) >= 3 and all(len(s.split()) <= 6 for s in sents[:3]) and all(s[-1:] in ".!?" for s in sents[:3]):
            res.warnings.append(("choppy-sentences", "three short sentences in a row reads staged; run them together"))
    return res


def check_send(text, kind="", channel="", reply_to=None, to_name=None, subject=""):
    """For sender code: returns (ok, reason). Fails closed on internal errors."""
    try:
        r = lint(text, channel_for(kind, channel), reply_to=reply_to, to_name=to_name, subject=subject)
        return r.ok, r.reason()
    except Exception as e:  # noqa: BLE001
        return False, "voice-lint error, failing closed: %s: %s" % (type(e).__name__, e)


def errors_for(text, kind="", channel="", reply_to=None, to_name=None, subject=""):
    """List-of-strings form for senders that collect lint problems (empty list = clean). Fails closed."""
    ok, why = check_send(text, kind=kind, channel=channel, reply_to=reply_to, to_name=to_name, subject=subject)
    return [] if ok else [why]


# ---------------------------------------------------------------- CLI
def _read_text(a):
    if a.text is not None:
        return a.text
    if a.text_file:
        return Path(a.text_file).read_text(encoding="utf-8", errors="replace")
    return sys.stdin.read()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pre-send voice lint (exit 19 = blocked).")
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("check")
    c.add_argument("--channel", default="public", help=",".join(CHANNELS))
    c.add_argument("--kind", default="", help="policy.py kind, overrides --channel when known")
    c.add_argument("--reply-to", action="append", default=[], help="X reply target handle (repeatable)")
    c.add_argument("--to-name", default="")
    c.add_argument("--subject", default="")
    c.add_argument("--text")
    c.add_argument("--text-file")
    c.add_argument("--json", action="store_true")
    sub.add_parser("selftest")
    a = ap.parse_args(argv)
    if a.cmd == "selftest":
        import unittest
        here = str(Path(__file__).resolve().parent)
        sys.path.insert(0, here)
        suite = unittest.defaultTestLoader.loadTestsFromName("test_voice_lint")
        return 0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1
    if a.cmd != "check":
        ap.print_help()
        return 2
    try:
        text = _read_text(a)
    except OSError as e:
        print("usage error: %s" % e, file=sys.stderr)
        return 2
    ch = channel_for(a.kind, a.channel)
    r = lint(text, ch, reply_to=a.reply_to, to_name=a.to_name or None, subject=a.subject)
    if a.json:
        print(json.dumps(dict(r.as_dict(), channel=ch)))
    elif r.ok:
        print("voice-lint ok (%s)" % ch)
    else:
        print(r.reason())
    for code, msg in r.warnings:
        print("voice-lint warning [%s] %s" % (code, msg), file=sys.stderr)
    return 0 if r.ok else EXIT_BLOCK


if __name__ == "__main__":
    sys.exit(main())
