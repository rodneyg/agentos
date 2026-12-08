"""Pack actions: the only code allowed to make something leave the box.

The example send is a local mock. Real packs should return the message id supplied by their
provider, plus the provider name, instead of writing a local file as send evidence.
"""
import hashlib


def send(item, pack, approval):
    # Stable mock id for repeatable offline tests. This does not contact a provider.
    digest = hashlib.sha256((approval["item_id"] + approval["approval_id"]).encode()).hexdigest()[:20]
    return {"type": "provider", "provider": "example-mock", "message_id": "mock-" + digest}
