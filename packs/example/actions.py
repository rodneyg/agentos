"""Offline example action with deterministic provider-style proof."""


def send(item, pack, approval):
    """Return a receipt-shaped fake without writing a message file or contacting a provider."""
    return {
        "type": "provider",
        "provider": "example",
        "message_id": "example-%s" % approval["item_id"],
    }
