# Curated agent memory

- Shared infrastructure changes use a branch and pull request in private `rodneyg/agent-os`; CI must pass before merge.
- Use `safe_change.sh` only for live hot fixes. Back-port every hot fix through a pull request.
- Green-CI pull requests may be squash-merged after all checks pass. Never use `--auto`. Spending and security changes need owner approval.
- Before routing, read `TASK_RULES.md`, `docs/CAPABILITIES.md`, and this reconciled memory.
