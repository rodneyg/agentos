#!/bin/bash
# Install a validated Playwright flow script from a task folder into ~/playwright-flows (added Nov 19 2026 8 PM ET).
# Lesson from T-784/T-785/T-786/T-791/T-796/T-805: tasks built working inspectors but could not install them
# because ~/playwright-flows had no git and isolation forbade shared writes. This is the one sanctioned path.
# Usage: install_flow.sh <task-dir> <script.mjs relative to task-dir> [target-name.mjs] [--replace]
# Rules: the task folder must hold passing evidence (check.tsv with exit 0, or RESULT.json/run-result.json),
# `node --check` must pass, an existing target is only replaced with --replace, and every install is a git commit.
set -euo pipefail
DIR="$(cd "$1" && pwd)"; SRC="$DIR/$2"; NAME="${3:-$(basename "$2")}"; REPLACE="${4:-}"
[ "$NAME" = "--replace" ] && { NAME="$(basename "$2")"; REPLACE="--replace"; }
FLOWS="$HOME/playwright-flows"; TID="$(basename "$DIR" | cut -d- -f1-2)"
[ -f "$SRC" ] || { echo "no source $SRC"; exit 2; }
case "$NAME" in *.mjs|*.js) ;; *) echo "target must be .mjs or .js"; exit 2;; esac
case "$NAME" in */*) echo "target must be a bare file name"; exit 2;; esac
ev=0
[ -f "$DIR/check.tsv" ] && awk -F'\t' 'NR>1 && $0 ~ /\t0(\t|$)/ {f=1} END {exit !f}' "$DIR/check.tsv" && ev=1
for j in "$DIR/RESULT.json" "$DIR/run-result.json"; do [ -s "$j" ] && ev=1; done
[ "$ev" = 1 ] || { echo "no passing evidence (check.tsv exit 0 or RESULT.json) in $DIR"; exit 3; }
node --check "$SRC"
LOCK="$FLOWS/.install.lock"
for i in $(seq 1 30); do mkdir "$LOCK" 2>/dev/null && break; sleep 2; done
[ -d "$LOCK" ] || { echo "lock busy"; exit 4; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT
cd "$FLOWS"
if [ -e "$NAME" ] && [ "$REPLACE" != "--replace" ]; then
  if cmp -s "$SRC" "$NAME"; then echo "already installed (identical): $FLOWS/$NAME"; exit 0; fi
  echo "target exists: $FLOWS/$NAME (pass --replace; old version stays in git history)"; exit 5
fi
cp "$SRC" "$NAME"
git add "$NAME"
git -c user.name="Agent Queue" -c user.email="agent-queue@localhost" commit -qm "$TID: install $NAME from $(basename "$DIR")" || true
echo "installed $FLOWS/$NAME at $(git rev-parse --short HEAD)"
echo -e "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET')\t$TID\tinstall_flow\t$NAME\t$(git rev-parse --short HEAD)" >> "$HOME/agent-queue/events.log"
