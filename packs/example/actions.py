"""Fake pack action that returns a provider-style receipt for offline examples."""


def send(item, pack, approval):
    return {"type": "provider", "provider": "example-mock",
            "message_id": "mock-%s" % approval["item_id"]}
