"""Offline example action with the same receipt shape as a provider-backed send."""


def send(item, pack, approval):
    """Return provider proof without contacting a real service or writing a message file."""
    return {
        "provider": "example",
        "message_id": "example-%s" % approval["item_id"],
    }
