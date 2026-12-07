#!/usr/bin/env python3
"""Send researched economic outreach (podcast sponsor and partner pitches) from a JSON list through the same guarded path as
outreach_sender: lint, send_queue check/reserve, Gmail web send with Sent verification, record-sent. No Codex, no desktop.
Never resends (ledger and Gmail Sent are checked first). Vouch mail is held by send_queue.preflight_vouch_hold.

  python3 tools/direct_send.py drafts.json [--dry-run]
  drafts.json: [{"company","to","subject","body","task"}]  (body is written without the close; the business footer is appended)
"""
import json, re, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import outreach_sender as o
import business_footer


def lint_pitch(draft, approved=None):
    errs = []
    to, subj, body = (draft.get("to") or "").strip().lower(), draft.get("subject") or "", draft.get("body") or ""
    if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", to):
        errs.append("bad recipient")
    hay = f"{draft.get('company', '')} {to} {subj}".lower()
    if any(x in hay for x in o.EXCLUDE):
        errs.append("excluded name")
    if any(ch in subj + body for ch in ("\u2014", "\u2013")):
        errs.append("em or en dash")
    try:  # Dec 5 2026: human voice rule (tools/voice_lint.py)
        import voice_lint
        errs.extend(voice_lint.errors_for(body, kind="email", subject=subj))
    except Exception as e:  # noqa: BLE001
        errs.append(f"voice_lint unavailable, failing closed: {type(e).__name__}")
    if o.ENTITY_RE.search(subj + body):
        errs.append("business entity named")
    if o.PATH_RE.search(subj + body):
        errs.append("local path")
    for hit in o.privacy_guard.find_pii(subj + "\n" + body):
        errs.append("personal detail: " + hit)
    if not (8 <= len(subj) <= 90):
        errs.append("subject length")
    if "Example Owner" not in body:
        errs.append("sign-off missing")
    if not body.rstrip().endswith(o.CLOSE):
        errs.append("close must end the body exactly")
    if not (200 <= len(body) <= 2600):
        errs.append("body length")
    for e in o.consulting_copy.lint_bad_outreach_copy(subj, body, company=draft.get("company", "")):
        if e not in errs:
            errs.append(e)
    return errs


def main(argv):
    dry = "--dry-run" in argv
    drafts = json.loads(Path(argv[1]).read_text())
    queue = o.Q if hasattr(o, "Q") else Path.home() / "agent-queue"
    if not dry:
        hb = o.halt_or_pause_block(queue, is_reply=False)
        if hb:
            print(f"HALTED/PAUSED: {hb}", flush=True)
            return 13
    td = Path(tempfile.mkdtemp(prefix="T-direct-", dir=str(queue / "tmp")))
    results = []
    for d in drafts:
        if not d["body"].rstrip().endswith(o.CLOSE):
            d["body"] = d["body"].rstrip() + "\n\n" + o.CLOSE
        r = o.process_draft(queue, d, td, {d["to"].lower(): {}}, dry_run=dry, lint_fn=lint_pitch)
        results.append(r)
        print(r["status"], r["company"], r["to"], r["message_id"], r["skip_reason"], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
