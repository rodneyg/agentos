"""Provider action adapter for the example pack.

A provider integration must be supplied by the pack. The example has none, so it fails closed
and never represents a local file as evidence that a message was sent.
"""


def validate_provider_result(result):
    """Return normalized proof only for a provider response with a real message id."""
    if not isinstance(result, dict):
        raise RuntimeError("provider returned no message receipt")
    message_id = result.get("message_id")
    if not isinstance(message_id, str) or not message_id.strip():
        raise RuntimeError("provider response has no usable message_id")
    return {"type": "provider_message", "message_id": message_id.strip()}


def send_with_provider(item, pack, approval, provider_send):
    """Call an injected provider adapter and return provider receipt proof."""
    if not callable(provider_send):
        raise RuntimeError("provider integration is not configured; nothing was sent")
    return validate_provider_result(provider_send(item, approval))


def send(item, pack, approval):
    """Default example action: no provider configured, so no send is attempted."""
    raise RuntimeError("provider integration is not configured; nothing was sent")
