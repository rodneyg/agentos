#!/bin/bash
# Incident regression suite (COS audit, Nov 20 2026). One test per real incident; every test runs in
# a temp queue and temp HOME with messaging, model and network subprocesses blocked.
#   run_regressions.sh [--quiet] [--unit] [name-filter ...]
# AQ_ROOT=/path runs the suite against another copy (for example a restored known-good snapshot).
# Exits nonzero if any test fails.
HERE="$(cd "$(dirname "$0")" && pwd)"
exec /usr/bin/python3 "$HERE/_runner.py" "$@"
