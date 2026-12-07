#!/bin/bash
# Nov 22 2026 (t1140u part 7): the headless runner prompt says "no Messages", and agent handoff tickets
# (T-10031 Nov 21, T-11664 and T-11873 Nov 22) obeyed it and wrote BLOCKED, so no Instinct or Dots batch went
# out without Grok. For a ticket that is an authorized agent handoff, replace that clause with the playbook's
# narrow exception. Everything else in the prompt is unchanged.
handoff_prompt_adjust() {
  local dir="$1" prompt="$2" base
  base="$(basename "$dir")"
  if [[ "$base" =~ handoff-(instinct|dots) ]] || grep -qsE "standing Mini handoff rule" "$dir/TASK.md"; then
    local allow="no Messages app or GUI, EXCEPT this ticket is an AUTHORIZED AGENT HANDOFF under Rodney's saved send rule: you are allowed and expected to read the thread with ~/agent-queue/tools/imsg_read.py and send the handoff with ~/agent-queue/tools/imsg_send.sh, only to the agent named in TASK.md (Instinct +15555550101 or Dots), following ~/agent-queue/playbooks/agent-handoff.md (busy check, never send twice, no Mini file paths). No other recipient and no other Messages use."
    prompt="${prompt/no Messages./$allow}"
  fi
  printf '%s' "$prompt"
}
