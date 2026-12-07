# Shared capabilities

Agents can work in the private `rodneyg/agent-os` repository, create branches, open pull requests, and use CI to verify changes. Live hot fixes use `safe_change.sh` and require a pull-request back-port.

Read the detailed capability map in [`agents/CAPABILITIES.md`](../agents/CAPABILITIES.md) before concluding that a task cannot be done or asking how to obtain a capability. Treat stale scores as a reason to retest, not as a permanent restriction.


<!-- CURATED:routes START -->
- route | \b(dns|cname|a record|txt record|subdomain|godaddy)\b | Instinct | iMessage Instinct the exact record (type, host, value) with the task ID, then verify with dig and an https load | Rodney t1554u, Nov 26 2026
- route | \bchatgpt\b.{0,80}\b(post|send|paste|thread|conversation|learnings)\b|\bdelegation system learnings\b | Codex screen lane | Stage a screen ticket that posts to the named ChatGPT conversation, waits for the reply, and runs the returned final prompt exactly as written | Rodney t1558u, t1559u, Nov 26 2026
<!-- CURATED:routes END -->
