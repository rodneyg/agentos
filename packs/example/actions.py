"""Pack actions: the only code allowed to make something leave the box.

The example action is offline and returns a deterministic provider-style receipt. A real pack
calls Gmail, Slack or another provider here and returns its accepted message ID.
"""


def send(item, pack, approval):
    return {
        "type": "provider",
        "provider": "example",
        "message_id": "example-%s" % approval["item_id"],
    }
