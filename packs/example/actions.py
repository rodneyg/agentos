"""Pack actions: the only code allowed to make something leave the box.

The example sender is offline and fake. Its return value models the provider receipt required
from a real sender, without creating a local file or making a network request.
"""


def send(item, pack, approval):
    return {
        "type": "provider_message",
        "provider": "example-offline",
        "message_id": "example-%s" % approval["item_id"],
    }
