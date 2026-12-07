#!/usr/bin/env python3
"""Write the 5:00 AM ET Mini monitor brief to reports/. No iMessage."""
from __future__ import annotations

import datetime as dt
import io
import runpy
import sys
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
TOOLS = Path(__file__).resolve().parent
QUEUE = TOOLS.parent


def now_et():
    return dt.datetime.now(tz=ET)


def main() -> int:
    buf = io.StringIO()
    real = sys.stdout
    sys.stdout = buf
    try:
        # build_monitor_brief prints the brief and has no --out flag
        sys.argv = [str(TOOLS / "build_monitor_brief.py"), "--morning"]  # Nov 24 2026: adds the 8 learning questions
        try:
            runpy.run_path(str(TOOLS / "build_monitor_brief.py"), run_name="__main__")
        except SystemExit as e:
            if e.code not in (0, None):
                raise
    finally:
        sys.stdout = real
    text = buf.getvalue()
    reports = QUEUE / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    day = now_et().strftime("%Y-%m-%d")
    path = reports / f"morning-brief-{day}.md"
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    print(f"wrote {path} chars={len(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
