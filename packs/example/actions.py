"""Pack actions: the only code allowed to make something leave the box.

The example 'send' is fake. It writes the message to <state_dir>/outbox/<item>.eml and returns
that path as proof. Swap this for a real Gmail or Slack call in your own pack.
"""
import json
from pathlib import Path


def send(item, pack, approval):
    out = Path(approval["state_dir"]) / "outbox"
    out.mkdir(parents=True, exist_ok=True)
    f = out / ("%s.eml" % approval["item_id"])
    f.write_text("To: %s\nSubject: %s\nX-AgentOS-Approval: %s\n\n%s\n" % (
        item.get("to"), item.get("subject"), approval["approval_id"], item.get("body", "")))
    return {"type": "file", "path": str(f), "bytes": f.stat().st_size}
