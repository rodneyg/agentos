#!/bin/bash
# Test for the canonical capabilities change: scrub tests pass, rules section exists, generator emits the pointer.
set -e
Q="${AQ_ROOT:-$HOME/agent-queue}"
/usr/bin/python3 "$Q/tools/test_agent_memory_sync.py"
grep -q '^## Canonical capabilities and agent memory' "$Q/TASK_RULES.md"
out="$(mktemp)"; /usr/bin/python3 "$Q/tools/gen_agents_md.py" --out "$out" >/dev/null
grep -q 'docs/CAPABILITIES.md' "$out"; grep -q '"Canonical capabilities and agent memory"' "$out"; rm -f "$out"
/usr/bin/python3 "$Q/tools/test_capability_routes.py"
echo "canon test PASS"
