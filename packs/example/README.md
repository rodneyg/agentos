# Example pack

A tiny pack that shows the pack interface end to end.

- `pack.json`: lanes and caps, the `github-digest` ticket template, a daily routine, copy rules, and handoff rules.
- `playbooks/github-digest.md`: what the agent is told to do.
- `guards.py`: extra outbound checks (only the fake channel, no phone numbers).
- `actions.py`: a provider action adapter. It validates provider message ids and refuses to send when no provider integration is configured.
- `targets.json`: the only recipient allowed.
- `mock_runner.py`: a model-free runner so tests and CI can run the loop.
- `fixtures/notifications.json`: made-up notifications used when `gh` is not signed in.

Provider actions return `{"type": "provider_message", "message_id": "..."}` only after the provider returns a non-empty message id. A local file is not evidence that a provider sent a message. The example action has no provider configured and therefore refuses the send.

Copy this folder to `packs/<yours>/` (or keep it in a private repo and point `AGENTOS_PACK_DIR` at it) to start your own.
