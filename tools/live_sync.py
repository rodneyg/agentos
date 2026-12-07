#!/usr/bin/env python3
"""Detect and fix drift between merged agent-os tools and the live Mini copies (ALERT ECON-DATA, Company-24).

Merged fixes (#51, #55, #71, #74, #77, #80) never reached ~/agent-queue/tools, so the Company-24 wrong_stage alert
kept firing. Agents cannot write to the live tree, so the Mini's own loop runs this tool.

  live_sync.py check [--main DIR] [--live DIR]   exit 1 and list files whose live copy differs from main
  live_sync.py apply [--main DIR] [--live DIR]   back up each drifted live file, then write main's version

Main holds placeholders for owner values. Real values come from env (AQ_OWNER_DOMAIN, AQ_OWNER_EMAIL) and are
never stored in Git. Without them, apply refuses and check compares against the placeholders only.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

FILES = ("tools/funnels.py", "tools/econ_refresh.py")
PLACEHOLDERS = {"AQ_OWNER_DOMAIN": "exampleowner.com", "AQ_OWNER_EMAIL": "owner@example.com"}


def _subs(env: dict) -> list[tuple[str, str]]:
    return [(ph, env[k]) for k, ph in PLACEHOLDERS.items() if env.get(k)]


def expected(main_text: str, env: dict) -> str:
    """Main's text with placeholders replaced by the real owner values."""
    for ph, real in _subs(env):
        main_text = main_text.replace(ph, real)
    return main_text


def drifted(main: Path, live: Path, env: dict) -> list[str]:
    out = []
    for rel in FILES:
        m, l = main / rel, live / rel
        if not m.exists():
            continue
        if not l.exists() or l.read_text(encoding="utf-8") != expected(m.read_text(encoding="utf-8"), env):
            out.append(rel)
    return out


def apply(main: Path, live: Path, env: dict) -> list[str]:
    if len(_subs(env)) < len(PLACEHOLDERS):
        raise SystemExit("refusing to apply: set AQ_OWNER_DOMAIN and AQ_OWNER_EMAIL so owner values are kept")
    done = []
    stamp = time.strftime("%Y%m%d-%H%M")
    for rel in drifted(main, live, env):
        dst = live / rel
        if dst.exists():
            shutil.copy2(dst, dst.with_name(dst.name + f".bak-{stamp}-live-sync"))
        dst.write_text(expected((main / rel).read_text(encoding="utf-8"), env), encoding="utf-8")
        done.append(rel)
    return done


def missing(live: Path) -> list[str]:
    """Live files that do not exist. All missing means --live points at the wrong tree, not drift."""
    return [rel for rel in FILES if not (live / rel).exists()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("check", "apply"))
    ap.add_argument("--main", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--live", default=str(Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")))
    a = ap.parse_args(argv)
    mp, lp = Path(a.main), Path(a.live)
    gone = missing(lp)
    if len(gone) == len(FILES):
        print(f"no live tools under {lp}; pass the agent-queue root, not its tools dir")
        return 2
    if a.cmd == "check":
        d = drifted(mp, lp, os.environ)
        print("DRIFT " + " ".join(d) if d else "in sync")
        return 1 if d else 0
    done = apply(mp, lp, os.environ)
    print("applied " + (" ".join(done) if done else "nothing"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
