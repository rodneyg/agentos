# Example pack

A tiny pack that shows the pack interface end to end.

- `pack.json`: lanes and caps, the `github-digest` ticket template, a daily routine, copy rules, and handoff rules.
- `playbooks/github-digest.md`: what the agent is told to do.
- `guards.py`: extra outbound checks (only the fake channel, no phone numbers).
- `actions.py`: the fake send returns a provider-shaped mock message ID. Nothing leaves the box, and the mock ID is not delivery proof.
- `targets.json`: the only recipient allowed.
- `mock_runner.py`: a model-free runner so tests and CI can run the loop.
- `fixtures/notifications.json`: made-up notifications used when `gh` is not signed in.

Copy this folder to `packs/<yours>/` (or keep it in a private repo and point `AGENTOS_PACK_DIR` at it) to start your own.
