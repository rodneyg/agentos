#!/bin/bash
# Interview safety net. Fired by launchd (com.exampleowner.agentqueue.autopause) daily at 10:55;
# acts only on the autopause_at date in ~/agent-queue/CUTOFF. Runs pause.sh (screen jobs), then
# SIGSTOPs registered headless Codex jobs and records them in PAUSED so resume.sh continues them.
# Kills nothing, deletes nothing. Resume stays manual (Rodney says "resume" -> ~/agent-queue/resume.sh).
Q="$HOME/agent-queue"
day="$(grep '^autopause_at=' "$Q/CUTOFF" 2>/dev/null | cut -d= -f2 | cut -c1-10)"
[ "$(date +%Y-%m-%d)" = "$day" ] || { [ "${1:-}" = "--force" ] || exit 0; }
"$Q/pause.sh"
for dir in headless claude; do
for f in "$Q"/$dir/*.pid; do
  [ -e "$f" ] || continue
  pid="$(cat "$f")"; kill -0 "$pid" 2>/dev/null || continue
  tree="$(/usr/bin/python3 - "$pid" <<'PY'
import subprocess,sys
root=int(sys.argv[1]); out=subprocess.check_output(["ps","-axo","pid=,ppid="],text=True)
kids={}
for l in out.split():
    pass
rows=[tuple(map(int,l.split())) for l in out.strip().splitlines()]
for p,pp in rows: kids.setdefault(pp,[]).append(p)
res=[root]; i=0
while i<len(res):
    res+=kids.get(res[i],[]); i+=1
print(",".join(map(str,res)))
PY
)"
  for p in ${tree//,/ }; do kill -STOP "$p" 2>/dev/null; done
  task="$(ps -o command= -p "$pid" | awk '{print $NF}')"
  printf 'pid=%s\ntask=%s\ntree=%s\n' "$pid" "$task" "$tree" >> "$Q/PAUSED"
  echo "$(date) autopause stopped $dir $pid ($task)" >> "$Q/screen.log"
done
done
echo "$(date) autopause done (interview window)" >> "$Q/screen.log"
