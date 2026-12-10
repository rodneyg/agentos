"""Pack actions: the only code allowed to make something leave the box.

The example action is fake and returns a provider-shaped receipt for offline use.
Replace it with a real provider call in a private pack.
"""


def send(item, pack, approval):
    return {"type": "provider", "provider": "example-mock",
            "message_id": "mock-%s" % approval["item_id"]}
