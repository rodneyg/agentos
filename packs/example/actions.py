"""Pack actions: the only code allowed to make something leave the box."""


def _provider_proof(result):
    """Require a provider-issued message ID, never a local file as send proof."""
    if not isinstance(result, dict):
        raise RuntimeError("provider send must return a mapping with message_id")
    message_id = result.get("message_id")
    if not isinstance(message_id, str) or not message_id.strip():
        raise RuntimeError("provider send returned no message_id")
    return {"type": "provider_message", "message_id": message_id.strip()}


def send(item, pack, approval):
    """Example provider action; a real pack replaces this callback with its API client.

    The callback receives the approved item and approval metadata and must return the
    provider's message ID. It is intentionally absent from the example pack, so this
    public example cannot send anything or manufacture delivery proof.
    """
    provider_send = pack.data.get("provider_send")
    if not callable(provider_send):
        raise RuntimeError("example pack has no provider_send callback; nothing was sent")
    return _provider_proof(provider_send(item, approval))
