#!/bin/bash
# desktop_guard: Rodney-session side. Usage: run_isolation_test.sh A|B  (B = with viewer minimized)
P=${1:-A}; Q=~/agent-queue; S=/Users/Shared/agentuser; G=$Q/tools/desktop_guard.py
E=$Q/handoffs/agentuser/evidence-$(date +%Y%m%d-%H%M%S)-$P; mkdir -p $E
/usr/bin/python3 $G snapshot --json > $E/rodney-before.json
echo $P > $S/phase 2>/dev/null; cp $Q/handoffs/agentuser/isolation_job.sh $S/jobs/iso-$P-$$.sh
for i in $(seq 1 60); do [ -e $S/out/iso-$P-$$.done ] && break; sleep 2; done
/usr/bin/python3 $G snapshot --json > $E/rodney-after.json
cp $S/out/iso-$P-$$.log $S/out/mini-*-$P*.json $S/out/mini-screen-$P*.png $E/ 2>/dev/null
/usr/bin/python3 - "$E" << 'PY'
import json,sys,pathlib
e=pathlib.Path(sys.argv[1]); b=json.load(open(e/'rodney-before.json')); a=json.load(open(e/'rodney-after.json'))
keys=['frontmost','mouse','clipboard_hash','chrome_windows']
for k in keys: print(k,'PASS' if b.get(k)==a.get(k) else f'CHANGED {b.get(k)} -> {a.get(k)} (compare idle: user may have moved)')
m=json.load(open(next(e.glob('mini-snap-end-*.json'))))
print('agentuser frontmost',m.get('frontmost'),'clip',m.get('clipboard_hash','')[:12],'vs rodney clip',a.get('clipboard_hash','')[:12])
PY
