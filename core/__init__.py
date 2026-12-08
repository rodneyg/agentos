"""AgentOS core: a small, generic runtime for running CLI coding agents off a ticket queue.

Pieces (all stdlib, no network unless a runner or pack action needs it):
  config        load agentos.json and resolve the active pack and state directory
  pack          the pack interface (playbooks, copy rules, targets, lanes, guards, actions)
  ticketqueue   file-based ticket queue with locked state transitions
  lanes         per-lane caps plus a memory pressure and swap hold
  breaker       per-lane outcome circuit breaker
  provider_breaker provider outage breaker based on runner log text
  approvals     fail-closed approval record: one fresh approval id per outbound item
  verify        done-only-with-proof verification gate
  runners       adapters for Codex CLI, Claude Code CLI and a deterministic mock
  dispatch      pick a ticket, gate it, run it, verify it, record the outcome
  orchestrator  orchestrator registry plus a handoff snapshot any model can read
  routines      interval routines that create tickets when due
Personal data never lives in core. It lives in a pack.
"""
__version__ = "0.1.0"
