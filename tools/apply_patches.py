#!/usr/bin/env python3
"""Apply anchor patches (JSON list of {file, old, new}) to live queue files.

Idempotent: an entry whose `new` text is already present is skipped. An `old` anchor that is
missing or not unique fails the whole run before anything is written, so a concurrent edit by
another worker is never clobbered by a whole-file copy. Writes use a new inode (tmp + rename).
Usage: apply_patches.py PATCHES.json [--queue DIR] [--check]
"""
import argparse
import json
import os
import sys
from pathlib import Path


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("patches")
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    entries = json.loads(Path(args.patches).read_text())
    texts, todo, problems = {}, [], []
    for n, e in enumerate(entries):
        path = queue / e["file"]
        if e["file"] not in texts:
            try:
                texts[e["file"]] = path.read_text()
            except OSError as err:
                problems.append(f"{n} {e['file']}: {err}")
                continue
        body = texts[e["file"]]
        if e["new"] in body:
            print(f"skip  {n} {e['file']} (already applied)")
            continue
        count = body.count(e["old"])
        if count != 1:
            problems.append(f"{n} {e['file']}: anchor found {count} times")
            continue
        texts[e["file"]] = body.replace(e["old"], e["new"], 1)
        todo.append(e["file"])
        print(f"apply {n} {e['file']}")
    if problems:
        print("FAILED, nothing written:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    if args.check:
        print("check ok")
        return 0
    for name in sorted(set(todo)):
        path = queue / name
        tmp = path.with_name(path.name + f".patch-tmp.{os.getpid()}")
        tmp.write_text(texts[name])
        os.chmod(tmp, path.stat().st_mode)
        tmp.replace(path)
        print(f"wrote {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
