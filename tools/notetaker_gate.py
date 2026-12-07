#!/usr/bin/env python3
"""Free note taker gate (Rodney, Dec 4 2026, COS-284).

Chief of Staff auto-joins Rodney's VIDEO calls as the free note taker (summary and transcript afterward), but never
joins job interviews or any inappropriate or sensitive context. Rodney does not pay for a separate note-taker product.

  python3 tools/notetaker_gate.py --title "Call with X" [--join-type video] [--json]
  python3 tools/notetaker_gate.py --upcoming            # decide every meeting in state/upcoming-meetings.json
                                                        # and write state/notetaker-plan.json for Chief of Staff
Exit 0 = join allowed, 5 = do NOT join (reason printed). Unknown or ambiguous titles with any sensitive hint do not join.
"""
import argparse, json, os, re, sys
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
NEVER = re.compile(
    r"\b(interview|recruiter|recruiting|phone screen|screen(?:ing)?|hiring|offer|onboarding|salary|compensation|negotiat\w*|"
    r"hr|human resources|performance review|reference check|background check|"
    r"doctor|dr\.|dentist|therap\w*|counsel\w*|medical|clinic|health|physical|"
    r"attorney|lawyer|legal|court|nda|settlement|"
    r"bank|credit\w*|loan|hardship|debt|tax|cpa|accountant|"
    r"confidential|private|personal|family|funeral|wedding|"
    r"healthcare|linkedin|company-14|company-13|company-04|company-06)\b", re.I)
VIDEO = {"video"}


def decide(title, join_type="video", extra=""):
    text = f"{title} {extra}"
    if (join_type or "").lower() not in VIDEO:
        return {"join": False, "reason": f"not a video meeting (join_type={join_type}); nothing to join"}
    m = NEVER.search(text)
    if m:
        return {"join": False, "reason": f"sensitive or interview context ('{m.group(0)}')"}
    return {"join": True, "reason": "video call, no interview or sensitive signal"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--title", default="")
    ap.add_argument("--join-type", default="video")
    ap.add_argument("--extra", default="")
    ap.add_argument("--upcoming", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.upcoming:
        d = json.loads((Q / "state" / "upcoming-meetings.json").read_text(encoding="utf-8"))
        plan = []
        for m in d.get("meetings", []):
            r = decide(m.get("title", ""), m.get("join_type", ""), m.get("location") or "")
            plan.append({"title": m.get("title"), "start": m.get("start"), "join_type": m.get("join_type"), **r})
        out = Q / "state" / "notetaker-plan.json"
        out.write_text(json.dumps({"rule": "rules/NOTETAKER_AND_BOOKING_RULE.md", "meetings": plan}, indent=1), encoding="utf-8")
        for p in plan:
            if p["join_type"] == "video":
                print(("JOIN " if p["join"] else "SKIP ") + f'{p["start"]} {p["title"]}: {p["reason"]}')
        return 0
    r = decide(a.title, a.join_type, a.extra)
    print(json.dumps(r) if a.json else ("JOIN: " if r["join"] else "DO NOT JOIN: ") + r["reason"])
    return 0 if r["join"] else 5


if __name__ == "__main__":
    sys.exit(main())
