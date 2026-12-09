"""Pack actions: the only code allowed to make something leave the box.

The example send is fake and returns the provider receipt shape without contacting a service.
Real packs return the provider message id, never a local artifact path.
"""


def send(item, pack, approval):
    return {"provider": "example", "message_id": "fake-%s" % approval["item_id"]}
