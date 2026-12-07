#!/bin/bash
# Keep the Mini awake for the Monday send window and the Tuesday Docomomo fallback.
# caffeinate needs no sudo. -i idle sleep, -s system sleep (AC power).
set -e
export TZ="${TZ:-America/Detroit}"
day="$(date +%m-%d)"
case "$day" in
  11-30)
    # 5:45 AM to 7:30 AM = 105 minutes
    exec /usr/bin/caffeinate -i -s -t 6300
    ;;
  12-01)
    # 5:45 AM to 9:30 AM = 225 minutes
    exec /usr/bin/caffeinate -i -s -t 13500
    ;;
  *)
    echo "mon1130_keep_awake: $day is not a target day; exiting"
    exit 0
    ;;
esac
