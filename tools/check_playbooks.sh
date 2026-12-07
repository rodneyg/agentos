#!/bin/bash
set -u
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
for root in "$Q/ready" "$Q/handoffs/backlog"; do
  [ -d "$root" ] || continue
  while IFS= read -r -d '' dir; do
    file="$dir/PLAYBOOK"
    if [ ! -f "$file" ]; then
      printf '%s\tMISSING\n' "${dir##*/}"
      continue
    fi
    name=$(sed -n '1p' "$file")
    if [ -n "$name" ] && [[ "$name" != */* ]] && [[ "$name" == *.md ]] && [ -f "$Q/playbooks/$name" ]; then
      printf '%s\tOK\n' "${dir##*/}"
    else
      printf '%s\tMISSING\n' "${dir##*/}"
    fi
  done < <(find "$root" -mindepth 1 -maxdepth 1 -type d -print0 | sort -z)
done
