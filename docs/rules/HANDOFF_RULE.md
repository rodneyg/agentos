# Mid-task handoff between Codex and Muse (Rodney, voice, Dec 4 2026 7:32 PM ET; permanent)

When Codex or Muse stalls or fails part way through a ticket, the next tool resumes from a handoff file instead of
restarting from TASK.md. Tool: `tools/task_handoff.py`. Tests: `python3 tools/test_task_handoff.py`.

## What the handoff file holds
`HANDOFF.md` (human) and `HANDOFF.json` (machine) in the ticket folder: goal (from TASK.md), done so far (CHECKPOINT.md
tail), current state (RESULT.md line and the agent's last log lines without the echoed prompt, secrets redacted), next
step (last `Next:` line in CHECKPOINT.md, or `--next`), files touched since launch, every git checkout with branch, HEAD,
uncommitted and committed files, and the handoff chain. An earlier handoff is kept as `HANDOFF.md.bak-<stamp>` and
`HANDOFF.json.bak-<stamp>`.

## Where it is wired
- `headless.sh` (Codex) and `screen.sh` (Codex screen jobs and Muse jobs, PLAYBOOK muse-writing) add a
  `RESUME FROM HANDOFF` line to the prompt when an open HANDOFF.json exists, and record the pickup in `picked_up_by`.
- Both runners write a handoff automatically when a run ends without `STATUS: SUCCESS` (exit, crash or wrapper timeout),
  so a plain retry on the same lane already resumes instead of restarting.

## Interface for the self-recovery fallback ladder (tools/self_recovery.py)
Call this on a stall or failure before requeueing:

    python3 ~/agent-queue/tools/task_handoff.py stall <ticket-dir> --from codex|muse [--reason "<why>"] [--next "<step>"] [--route]

- Without `--route`: writes HANDOFF.md and HANDOFF.json and leaves LANE and PLAYBOOK unchanged; the same lane resumes
  on retry.
- With `--route`: also points the ticket at the other tool. Codex -> Muse only for writing tickets (Muse is writing only,
  CAPABILITIES.tsv); this sets `LANE=screen` and `PLAYBOOK=muse-writing.md`. Muse -> Codex sets `LANE=headless` and renames
  the Muse playbook to `PLAYBOOK.muse-handoff-<stamp>`. Non-writing Codex work resumes on a fresh Codex. `LANE.original` is
  kept so attempts.py can return the ticket. Force a target with `--to codex|muse|claude|gemini`; `HANDOFF_NO_MUSE` in the
  folder blocks Codex -> Muse.
- Prints JSON: `{"handoff": path, "from", "to", "branch"}`; `"lane"` is added only with `--route`. Exit 0 on success.
- Python: `import task_handoff; task_handoff.write(dir, "codex", reason); task_handoff.route(dir, "muse")`.
- When the resumed run finishes: `task_handoff.py resolve <dir>` (optional; a SUCCESS result already ends it).

## Rules for the resuming tool
Do not redo steps listed as done; spot check the current state; continue at Next step on the same branch and checkout;
never re-send, re-submit, re-post or re-clone; append "Picked up by <tool>" and progress to CHECKPOINT.md.
Never put secrets in a handoff. The tool never deletes files.
