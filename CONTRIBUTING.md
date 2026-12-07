# Contributing

1. Create a feature branch from `main`.
2. Make the change and add an offline regression using a temporary root.
3. Run `AQ_ROOT="$PWD" HOME="$(mktemp -d)" bash tests/regressions/run_regressions.sh --quiet`.
4. Open a pull request and wait for CI.

Use this five-part pull request body: problem, change, verification, risks, and rollback. Shared-infrastructure changes go through this private repository and CI. Use live `safe_change.sh` only for hot fixes; back-port every hot fix through a branch and pull request.

After a live hot fix, run `python3 tools/agent_os_drift_check.py --live-dir "$HOME/agent-queue" --repo-dir .` from a checkout of this repository. The check normalizes known export substitutions and reports remaining code-level logic drift. It never writes into the live tree. The Mini's existing mid-run self-check (`tools/midrun_selfcheck.sh`, 01:00 and 03:30 ET) runs the same drift check and writes `state/agent-os-drift.txt`.

Branch protection is unavailable for this private repository on the current GitHub plan (GitHub returned HTTP 403 requiring Pro or public visibility). Keep the PR and passing-CI flow mandatory; do not make this repository public to enable protection.

When shared capabilities or rules change, update `agents/CAPABILITIES.md` and `docs/AGENT_MEMORY_SOURCE.md`, then run `python3 tools/agent_memory_sync.py` (or `--from-source`) to refresh `docs/AGENT_MEMORY.md` and `AGENTS.md`. On the Mini, pass `--live` to run the snapshot/reconcile path.
