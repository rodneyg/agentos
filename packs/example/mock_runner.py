"""Deterministic stand-in for a model, used by tests, CI and the no-CLI quickstart.

It does what the playbook asks using the fixture file, so the whole loop (queue, gate, verify,
approval, fake provider action) runs without any model or network.
"""
import json
from pathlib import Path

ORDER = {"review_requested": 0, "mention": 1, "assign": 2}


def run(ticket, workdir, pack):
    meta = ticket.get("meta") or {}
    items = json.loads(Path(meta["fixture"]).read_text())
    items.sort(key=lambda n: (ORDER.get(n["reason"], 9), n["repo"]))
    lines = ["# GitHub digest", ""]
    for n in items:
        lines.append("- %s: %s %s (%s)" % (n["repo"], n["type"], n["title"], n["reason"]))
    text = "\n".join(lines) + "\n"
    Path(workdir, "digest.md").write_text(text)
    result = {
        "status": "SUCCESS",
        "summary": "Summarized %d notifications." % len(items),
        "proof": [{"type": "file", "path": "digest.md"}],
        "outbound": [{"channel": "fake-email", "to": meta.get("send_to", "me@example.com"),
                      "subject": "GitHub digest: %d items" % len(items), "body": text}],
    }
    Path(workdir, "RESULT.json").write_text(json.dumps(result, indent=2))
