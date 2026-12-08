"""File-based ticket queue. One JSON file per ticket; state changes happen under a lock.

States: queued -> running -> (awaiting_approval ->) done | failed | blocked
"""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from . import util

STATES = ("queued", "running", "awaiting_approval", "done", "failed", "blocked")
TERMINAL = ("done", "failed", "blocked")


class TicketQueue:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "tickets"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lockfile = self.dir / "queue"

    def _path(self, tid: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", tid):
            raise ValueError("bad ticket id %r" % tid)
        return self.dir / ("%s.json" % tid)

    def create(self, title: str, kind: str = "task", lane: str = "default", prompt: str = "",
               playbook: str = "", meta: dict | None = None) -> dict:
        tid = "T-%s-%s" % (util.now().strftime("%Y%m%d-%H%M%S"), secrets.token_hex(2))
        t = {
            "id": tid, "title": title, "kind": kind, "lane": lane, "prompt": prompt,
            "playbook": playbook, "state": "queued", "created": util.iso(), "updated": util.iso(),
            "attempts": 0, "history": [{"at": util.iso(), "state": "queued"}], "meta": meta or {},
        }
        with util.locked(self.lockfile):
            util.write_json(self._path(tid), t)
        return t

    def get(self, tid: str) -> dict:
        t = util.read_json(self._path(tid))
        if t is None:
            raise KeyError(tid)
        return t

    def all(self) -> list[dict]:
        out = []
        for p in sorted(self.dir.glob("T-*.json")):
            t = util.read_json(p, default={})
            if t:
                out.append(t)
        return out

    def by_state(self, state: str) -> list[dict]:
        return [t for t in self.all() if t.get("state") == state]

    def transition(self, tid: str, new: str, expect: tuple | None = None, **fields) -> dict:
        if new not in STATES:
            raise ValueError("unknown state %s" % new)
        with util.locked(self.lockfile):
            t = self.get(tid)
            if expect and t["state"] not in expect:
                raise RuntimeError("ticket %s is %s, expected one of %s" % (tid, t["state"], expect))
            t.update(fields)
            t["state"] = new
            t["updated"] = util.iso()
            t["history"].append({"at": t["updated"], "state": new, **{k: v for k, v in fields.items() if k == "reason"}})
            util.write_json(self._path(tid), t)
        return t

    def claim_next(self, allowed_lanes: set[str] | None = None) -> dict | None:
        """Atomically move the oldest queued ticket in an allowed lane to running."""
        with util.locked(self.lockfile):
            for t in sorted(self.by_state("queued"), key=lambda x: x["created"]):
                if allowed_lanes is not None and t["lane"] not in allowed_lanes:
                    continue
                t["state"] = "running"
                t["attempts"] += 1
                t["updated"] = util.iso()
                t["history"].append({"at": t["updated"], "state": "running"})
                util.write_json(self._path(t["id"]), t)
                return t
        return None
