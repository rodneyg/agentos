#!/bin/bash
# Revert only the .metadata_never_index markers added on 2026-11-29
# for the Spotlight exclusion of agent-queue ticket trees.
#
# This script:
#   - removes only the marker files listed in
#     ~/agent-queue/state/spotlight-exclusion-20261129/markers-added.txt
#   - does not remove pre-existing markers (queue root, ready, parked,
#     tmp, and other trees marked before today, or any ~/T-* markers)
#   - does not delete any other files or folders
#   - does not revert the never_index.py / test_never_index.py code change
#     (copy the backups back if you also want that; paths are in the doc)
#
# Usage: bash ~/agent-queue/tools/spotlight_exclusion_revert.sh

set -euo pipefail

MANIFEST="${HOME}/agent-queue/state/spotlight-exclusion-20261129/markers-added.txt"

if [[ ! -f "$MANIFEST" ]]; then
  echo "revert aborted: manifest not found: $MANIFEST" >&2
  exit 1
fi

removed=0
missing=0
skipped=0

while IFS= read -r path || [[ -n "${path:-}" ]]; do
  [[ -z "$path" ]] && continue
  # Safety: only the marker filename, only under ~/agent-queue
  base="${path##*/}"
  if [[ "$base" != ".metadata_never_index" ]]; then
    echo "skip (not a marker file): $path" >&2
    skipped=$((skipped + 1))
    continue
  fi
  case "$path" in
    "${HOME}/agent-queue/"*)
      ;;
    *)
      echo "skip (outside agent-queue): $path" >&2
      skipped=$((skipped + 1))
      continue
      ;;
  esac
  if [[ ! -e "$path" ]]; then
    echo "already absent: $path"
    missing=$((missing + 1))
    continue
  fi
  if [[ ! -f "$path" ]]; then
    echo "skip (not a regular file): $path" >&2
    skipped=$((skipped + 1))
    continue
  fi
  # empty or not, it is a marker we added; remove only this file
  rm -f "$path"
  echo "removed $path"
  removed=$((removed + 1))
done < "$MANIFEST"

echo "revert done: removed=$removed already_absent=$missing skipped=$skipped"
echo "Code change not reverted. To restore never_index.py:"
echo "  cp -p ${HOME}/agent-queue/state/spotlight-exclusion-20261129/never_index.py.bak-20261129 ${HOME}/agent-queue/tools/never_index.py"
echo "  cp -p ${HOME}/agent-queue/state/spotlight-exclusion-20261129/test_never_index.py.bak-20261129 ${HOME}/agent-queue/tools/test_never_index.py"
