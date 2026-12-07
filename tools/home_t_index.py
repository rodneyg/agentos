"""Incremental leftover T-* directory index, keyed on directory mtime.

Callers (apply_stager, build_batch, headless_guard) use this so a full pass
does not re-scandir or re-grep thousands of finished leftover T-* evidence
dirs. The index never moves or deletes task folders. Finished leftovers can
be marked excluded from re-scans in a reversible state manifest; their last
known file list stays in the index so results stay the same.
"""
from __future__ import annotations

import json
import os
import time
from fnmatch import fnmatch
from pathlib import Path


INDEX_REL = "state/home-t-index.json"
FINISHED_AGE_SEC = 24 * 3600
NAMED_FILES = (
    "RESULT.md",
    "TASK.md",
    "CHECKPOINT.md",
    "pr.tsv",
    "candidates.tsv",
    "apply.tsv",
    "ashby-slugs.txt",
    "skipped.tsv",
)


def _disabled() -> bool:
    return os.environ.get("HOME_T_INDEX_OFF") == "1"


def default_cache_path(home: Path, queue: Path | None = None) -> Path:
    if queue is not None:
        return Path(queue) / INDEX_REL
    home = Path(home)
    guessed = home / "agent-queue"
    if guessed.is_dir():
        return guessed / INDEX_REL
    return home / "home-t-index.json"


def _load(path: Path | None) -> dict:
    if path is None:
        return {"dirs": {}, "exclude": {}}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {"dirs": {}, "exclude": {}}
    if not isinstance(data, dict):
        return {"dirs": {}, "exclude": {}}
    dirs = data.get("dirs")
    exclude = data.get("exclude")
    if not isinstance(dirs, dict):
        dirs = {}
    if not isinstance(exclude, dict):
        exclude = {}
    return {"dirs": dirs, "exclude": exclude}


def _dump(path: Path | None, data: dict) -> None:
    if path is None:
        return
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _list_named(dir_path: Path) -> tuple[list[str], bool]:
    files: list[str] = []
    has_evidence = False
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name == "evidence":
                            has_evidence = True
                        continue
                    if entry.name in NAMED_FILES or entry.name.endswith(".tsv"):
                        files.append(entry.name)
                except OSError:
                    continue
    except OSError:
        return [], False
    files.sort()
    return files, has_evidence


def _inspect_new(dir_path: Path, name: str, mtime: float) -> dict:
    files, has_evidence = _list_named(dir_path)
    has_result = "RESULT.md" in files
    result_mtime = None
    if has_result:
        try:
            result_mtime = (dir_path / "RESULT.md").stat().st_mtime
        except OSError:
            result_mtime = mtime
    return {
        "mtime": mtime,
        "name": name,
        "files": files,
        "has_result": has_result,
        "has_evidence": has_evidence,
        "result_mtime": result_mtime,
    }


class Index:
    def __init__(self, home: Path, cache_path: Path | None, data: dict):
        self.home = Path(home)
        self.cache_path = Path(cache_path) if cache_path is not None else None
        self.dirs: dict[str, dict] = data.get("dirs") or {}
        self.exclude: dict[str, dict] = data.get("exclude") or {}

    def save(self) -> None:
        _dump(self.cache_path, {"dirs": self.dirs, "exclude": self.exclude})

    def entry(self, path: Path | str) -> dict | None:
        return self.dirs.get(str(path))

    def is_excluded(self, path: Path | str) -> bool:
        rec = self.exclude.get(str(path))
        if not rec:
            return False
        ent = self.dirs.get(str(path))
        if not ent:
            return True
        # If the dir changed after it was excluded, the mark is stale.
        try:
            if float(rec.get("dir_mtime") or 0) != float(ent.get("mtime") or -1):
                return False
        except (TypeError, ValueError):
            return False
        return True

    def files_named(self, names: tuple[str, ...] | list[str], include_excluded: bool = True) -> list[Path]:
        want = set(names)
        found: list[Path] = []
        for key, ent in self.dirs.items():
            if not include_excluded and self.is_excluded(key):
                continue
            files = ent.get("files") or []
            for name in files:
                if name in want:
                    found.append(Path(key) / name)
        return found

    def dirs_matching(self, pattern: str, *, has_result: bool | None = None,
                      include_excluded: bool = True) -> list[Path]:
        out: list[Path] = []
        for key, ent in self.dirs.items():
            name = ent.get("name") or Path(key).name
            if not fnmatch(name, pattern):
                continue
            if has_result is not None and bool(ent.get("has_result")) != has_result:
                continue
            if not include_excluded and self.is_excluded(key):
                continue
            out.append(Path(key))
        return out

    def mark_finished(self, min_age_sec: float = FINISHED_AGE_SEC, now: float | None = None) -> int:
        """Exclude finished leftover T-* dirs from re-scans. Reversible: drop the
        exclude key, or set HOME_T_INDEX_OFF=1, or touch the directory.
        Does not move or delete any folder."""
        now = time.time() if now is None else now
        added = 0
        for key, ent in self.dirs.items():
            if not ent.get("has_result"):
                continue
            try:
                mtime = float(ent.get("mtime") or 0)
            except (TypeError, ValueError):
                continue
            if now - mtime < min_age_sec:
                continue
            prev = self.exclude.get(key)
            if prev and prev.get("dir_mtime") == mtime:
                continue
            self.exclude[key] = {
                "reason": "finished leftover",
                "dir_mtime": mtime,
                "result_mtime": ent.get("result_mtime"),
            }
            added += 1
        stale = [k for k in self.exclude if k not in self.dirs]
        for k in stale:
            self.exclude.pop(k, None)
        return added + len(stale)

    def clear_exclude(self, path: Path | str | None = None) -> None:
        if path is None:
            self.exclude.clear()
        else:
            self.exclude.pop(str(path), None)


def refresh(home: Path, cache_path: Path | None = None, now: float | None = None) -> Index:
    """Update the mtime index for T-* dirs under home. Unchanged dirs keep
    their cached file list; finished leftovers stay excluded until they change."""
    home = Path(home)
    if cache_path is None:
        cache_path = default_cache_path(home)
    data = {"dirs": {}, "exclude": {}} if _disabled() else _load(cache_path)
    idx = Index(home, None if _disabled() else cache_path, data)
    if _disabled() or not home.is_dir():
        return idx
    seen: set[str] = set()
    changed = False
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False) or not entry.name.startswith("T-"):
                        continue
                    key = entry.path
                    seen.add(key)
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                    prev = idx.dirs.get(key)
                    if prev and prev.get("mtime") == mtime and "files" in prev:
                        continue
                    idx.dirs[key] = _inspect_new(Path(key), entry.name, mtime)
                    # A write invalidates a previous exclude for this path.
                    if key in idx.exclude and idx.exclude[key].get("dir_mtime") != mtime:
                        idx.exclude.pop(key, None)
                    changed = True
                except OSError:
                    continue
    except OSError:
        return idx
    for stale in [k for k in idx.dirs if k not in seen]:
        idx.dirs.pop(stale, None)
        idx.exclude.pop(stale, None)
        changed = True
    if idx.mark_finished(now=now):
        changed = True
    if changed or not Path(cache_path).is_file():
        idx.save()
    return idx


def files_named(home: Path, names: tuple[str, ...] | list[str],
                cache_path: Path | None = None, include_excluded: bool = True) -> list[Path]:
    return refresh(home, cache_path).files_named(names, include_excluded=include_excluded)
