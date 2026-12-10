"""Fake provider action for the example pack. It never sends a real message."""


def send(item, pack, approval):
    return {"type": "provider", "provider": "example-mock",
            "message_id": "mock-%s" % approval["item_id"]}
