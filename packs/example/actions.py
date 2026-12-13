"""Pack actions used by the offline example.

The fake provider never contacts anyone. It returns provider-style proof with an
opaque message id, matching the contract a real provider adapter must satisfy.
"""
import hashlib


def send(item, pack, approval):
    """Return provider receipt metadata, not a local file path."""
    seed = "\0".join((str(approval["approval_id"]), str(approval["item_id"])))
    message_id = "example-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    return {"type": "provider", "provider": "example", "message_id": message_id}
