#!/usr/bin/env python3
"""iMessage metadata only (Rodney, Dec 4 2026 8:05 PM ET: prove coverage, do not read content).
Reads ~/Library/Messages/chat.db read-only and returns COUNTS and AGES per class of thread:
  instinct / dots (our own agents) and other (real people).  No text, no handle, no attachment name is read or returned.
A chat 'awaits a reply' when its newest message is inbound (is_from_me = 0) and newer than 72 h.
Exit 0 with {"readable": false} when Full Disk Access is missing (never raises)."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

DB = Path.home() / "Library/Messages/chat.db"
AGENTS = {"+15555550101": "instinct", "+15555550102": "dots"}
APPLE_EPOCH = 978307200
WINDOW_H = 72

SQL = """
select c.ROWID, c.chat_identifier,
       (select m.is_from_me from message m join chat_message_join j on j.message_id=m.ROWID where j.chat_id=c.ROWID order by m.date desc limit 1),
       (select max(m.date) from message m join chat_message_join j on j.message_id=m.ROWID where j.chat_id=c.ROWID)
from chat c
"""


def _kind(ident: str) -> str:
    """Class from the identifier shape only (no content): person (phone number or Apple ID), short_code (automated), group, other."""
    if ident.startswith("chat"):
        return "group"
    digits = ident.lstrip("+")
    if digits.isdigit():
        return "short_code" if len(digits) <= 7 else "person"
    if "@" in ident:
        return "person"
    return "other"


def _connect(tmp: list[str]) -> sqlite3.Connection:
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=3)
        con.execute("select 1 from chat limit 1")
        return con
    except sqlite3.Error:
        d = tempfile.mkdtemp(prefix="imsg-meta-")
        tmp.append(d)
        for suf in ("", "-wal", "-shm"):
            if Path(str(DB) + suf).exists():
                shutil.copy(str(DB) + suf, os.path.join(d, "chat.db" + suf))
        return sqlite3.connect(f"file:{d}/chat.db?mode=ro", uri=True, timeout=3)


def read(now: float | None = None) -> dict:
    now = now or time.time()
    out = {"readable": False, "read_at": time.strftime("%Y-%m-%d %H:%M ET", time.localtime(now)), "classes": {}}
    tmp: list[str] = []
    try:
        con = _connect(tmp)
        rows = con.execute(SQL).fetchall()
    except (sqlite3.Error, OSError, PermissionError) as exc:
        out["error"] = type(exc).__name__
        return out
    finally:
        for d in tmp:
            shutil.rmtree(d, ignore_errors=True)
    out["readable"] = True
    for _rid, ident, from_me, d in rows:
        if d is None:
            continue
        age_h = (now - (d / 1e9 + APPLE_EPOCH)) / 3600
        if age_h > WINDOW_H:
            continue
        cls = AGENTS.get(ident or "") or _kind(ident or "")
        c = out["classes"].setdefault(cls, {"active_72h": 0, "awaiting_reply": 0, "oldest_wait_h": 0.0})
        c["active_72h"] += 1
        if from_me == 0:
            c["awaiting_reply"] += 1
            c["oldest_wait_h"] = round(max(c["oldest_wait_h"], age_h), 1)
    return out


CACHE_REL = "state/imsg-metadata.json"


def write_cache(queue: Path, now: float | None = None) -> dict:
    """Run from a context that HAS Full Disk Access (an agent shell, not launchd python): writes counts only, atomically."""
    out = read(now)
    out["written_epoch"] = int(now or time.time())
    if out.get("readable"):
        p = Path(queue) / CACHE_REL
        tmp = p.with_name(p.name + ".new.%d" % os.getpid())
        tmp.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    return out


def read_cache(queue: Path, max_age_s: float, now: float | None = None) -> dict | None:
    try:
        d = json.loads((Path(queue) / CACHE_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (now or time.time()) - d.get("written_epoch", 0) > max_age_s:
        return None
    d["from_cache"] = True
    return d


if __name__ == "__main__":
    import sys
    if "--write" in sys.argv:
        r = write_cache(Path.home() / "agent-queue")
        print("wrote cache" if r.get("readable") else "chat.db not readable here (needs Full Disk Access)")
    else:
        print(json.dumps(read(), indent=1))
