"""Example local action. Its mock ID is not proof of real provider delivery."""


def send(item, pack, approval):
    return {"type": "provider", "provider": "example-mock",
            "message_id": "mock-%s" % approval["item_id"], "mock": True}
