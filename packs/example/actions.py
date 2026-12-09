"""Pack actions: the only code allowed to make something leave the box.

The example action is an offline fake provider. It returns a provider message ID and
never writes a message file or contacts a service.
"""
from hashlib import sha256
import json


def send(item, pack, approval):
    """Return provider-style proof for a deterministic, offline fake send."""
    payload = json.dumps({
        "item_id": approval["item_id"],
        "approval_id": approval["approval_id"],
        "to": item.get("to"),
        "subject": item.get("subject"),
        "body": item.get("body", ""),
    }, sort_keys=True, separators=(",", ":"))
    message_id = "example-" + sha256(payload.encode("utf-8")).hexdigest()[:24]
    return {"type": "provider", "provider": "example", "message_id": message_id}
