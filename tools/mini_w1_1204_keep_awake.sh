#!/bin/bash
# Keep the Mini awake for the Sat Dec 5 MINI-W1-1204 send window.
set -e
export TZ="${TZ:-America/Detroit}"
day="$(date +%Y-%m-%d)"
if [ "$day" = "2026-12-05" ]; then
  # 5:50 AM to 6:40 AM = 50 minutes
  exec /usr/bin/caffeinate -i -s -t 3000
fi
echo "mini_w1_1204_keep_awake: $day is not the target day; exiting"
exit 0
