#!/bin/bash
# COS-304 regression: linkless podcast/recording/call events pause screen work;
# in-person gym/meetup events do not. Runs meeting_classify.py active on fixtures.
set -u
T="$(mktemp -d /tmp/cos304.XXXXXX)"
C="$HOME/agent-queue/tools/meeting_classify.py"
pass=0; fail=0
mk() { # name json
  printf '%s\n' "$2" > "$T/$1.json"
}
check() { # desc fixture now expect_kind
  out="$(/usr/bin/python3 "$C" active --queue "$T" --meetings "$T/none.tsv" --upcoming "$T/$2.json" --now "$3" 2>&1)"
  kind="$(printf '%s' "$out" | cut -f1)"
  if [ "$kind" = "$4" ]; then echo "PASS: $1"; pass=$((pass+1)); else echo "FAIL: $1 (got '$out')"; fail=$((fail+1)); fi
}
ev() { # title start end loc
  printf '{"title":"%s","start":"%s","end":"%s","join_type":"other","join_url":null,"pauses_computer":false,"location":"%s"}' "$1" "$2" "$3" "$4"
}
D=2026-12-04
mk podcast "{\"meetings\":[$(ev 'Bamboo Example City founder meetup (time TBD)' ${D}T17:00:00-05:00 ${D}T20:00:00-05:00 'Bamboo Example City'),$(ev 'Podcast' ${D}T17:30:00-05:00 ${D}T18:00:00-05:00 '')]}"
mk gym "{\"meetings\":[$(ev '[In person] Gym (optional)' ${D}T10:15:00-05:00 ${D}T10:55:00-05:00 'Example Gym')]}"
mk meetup "{\"meetings\":[$(ev 'Bamboo Example City founder meetup (time TBD)' ${D}T17:00:00-05:00 ${D}T20:00:00-05:00 'Bamboo Example City')]}"
mk bto "{\"meetings\":[$(ev 'Beat The Odds recording' ${D}T19:00:00-05:00 ${D}T20:00:00-05:00 '')]}"
mk call "{\"meetings\":[$(ev 'Call with Dre' ${D}T12:00:00-05:00 ${D}T12:30:00-05:00 '')]}"
mk stream "{\"meetings\":[{\"title\":\"Sync\",\"start\":\"${D}T13:00:00-05:00\",\"end\":\"${D}T13:30:00-05:00\",\"join_type\":\"video\",\"join_url\":\"https://streamyard.com/abc\",\"pauses_computer\":true}]}"
check "linkless Podcast overlapping a non-video meetup pauses" podcast ${D}T17:25:00-05:00 VIDEO
check "podcast pauses at 10 min lead (17:20)" podcast ${D}T17:20:00-05:00 VIDEO
check "meetup alone before podcast window does not pause" podcast ${D}T17:05:00-05:00 NOPAUSE
check "gym does not pause" gym ${D}T10:30:00-05:00 NOPAUSE
check "in-person meetup does not pause" meetup ${D}T18:30:00-05:00 NOPAUSE
check "Beat The Odds recording pauses" bto ${D}T19:30:00-05:00 VIDEO
check "linkless call pauses" call ${D}T12:10:00-05:00 VIDEO
check "streamyard link pauses" stream ${D}T13:10:00-05:00 VIDEO
# classify-level check
echo '{"summary":"Olivetown dinner","start":"2026-12-07T19:30:00-05:00","end":"2026-12-07T21:00:00-05:00","location":"Example Restaurant Olivetown"}' > "$T/d.json"
p="$(/usr/bin/python3 "$C" classify --event-json "$T/d.json" | /usr/bin/python3 -c 'import json,sys;print(json.load(sys.stdin)["pauses_computer"])')"
if [ "$p" = "False" ]; then echo "PASS: Olivetown dinner (no 'live' false positive) does not pause"; pass=$((pass+1)); else echo "FAIL: Olivetown dinner pauses"; fail=$((fail+1)); fi
echo "cos304: $pass passed, $fail failed (fixtures in $T)"
[ "$fail" -eq 0 ]
