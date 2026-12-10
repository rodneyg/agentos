"""Example provider action returning a receipt identifier instead of a local file."""


def send(item, pack, approval):
    """Simulate a provider receipt offline; real packs return the provider's message id."""
    return {
        "type": "provider",
        "provider": "example",
        "message_id": "example-%s" % approval["item_id"],
    }
