#!/usr/bin/env python3
"""Test restore for the system backup (Dec 4 2026). Clones a backup tag (default: newest) from the private
repo into ~/agent-system-backup-restore-test/<tag> and compares every included path with the live source.
Read only on the source; never deletes anything. Files edited after the backup show as 'changed since backup'.
Usage: verify_backup_restore.py [TAG]"""
import filecmp, os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import system_backup as sb

def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else None
    if not tag:
        out = subprocess.run(["git", "ls-remote", "--tags", "--refs", sb.REMOTE, "backup-*"], capture_output=True, text=True, check=True).stdout
        tag = sorted(l.split("refs/tags/")[1] for l in out.splitlines())[-1]
    dest = Path.home() / "agent-system-backup-restore-test" / tag
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--branch", tag, "--depth", "1", sb.REMOTE, str(dest)], check=True)
    files, skipped = sb.select_files()
    files = sb.drop_binary(sb.apply_exclude(files, skipped), skipped)
    same = changed = missing = 0
    changed_list, missing_list = [], []
    for p, rel, size in files:
        c = dest / rel
        if not c.exists():
            missing += 1; missing_list.append(rel)
        elif filecmp.cmp(str(p), str(c), shallow=False):
            same += 1
        else:
            changed += 1; changed_list.append(rel)
    print("tag %s cloned to %s" % (tag, dest))
    print("compared %d included files: identical %d, changed since backup %d, missing from backup %d" % (len(files), same, changed, missing))
    for r in changed_list[:15]: print("  changed:", r)
    for r in missing_list[:15]: print("  missing:", r)
    return 0 if missing == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
