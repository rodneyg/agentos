"""File-based ticket queue. One JSON file per ticket; state changes happen under a lock.

States: queued -> running -> (awaiting_approval ->) done | failed | needs_human
BLOCKED is not a worker state and cannot be terminal. needs_human is the escalation
state, and it is rejected unless path_a, path_b and path_c were executed and recorded.
"""
from __future__ import annotations

import re
import secrets
from pathlib import Path

from . import util
from .lanes import lane_priority

STATES = ("queued", "running", "awaiting_approval", "done", "failed", "needs_human")
TERMINAL = ("done", "failed", "needs_human")
FALLBACK_PATHS = ("path_a", "path_b", "path_c")


class EscalationError(ValueError):
    """Raised when a ticket tries to reach a human without three recorded fallback attempts."""


class PreemptError(RuntimeError):
    """Raised after a failed preemption has been rolled back. No ticket was left half-moved."""


def validate_escalation(ticket: dict) -> None:
    """Reject human escalation unless each fallback path was executed and has a result.

    A path counts only when the record says executed is True and result is a dict
    that includes outcome. Names alone, or a result with no outcome, do not count.
    """
    attempts = (ticket or {}).get("fallback_attempts") or []
    seen = {}
    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        path = attempt.get("path")
        if path not in FALLBACK_PATHS or attempt.get("executed") is not True:
            continue
        result = attempt.get("result")
        if isinstance(result, dict) and "outcome" in result:
            seen[path] = attempt
    missing = [path for path in FALLBACK_PATHS if path not in seen]
    if missing:
        raise EscalationError(
            "escalation rejected: fallback attempts not recorded for %s" % ", ".join(missing)
        )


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
        if str(new).strip().upper() == "BLOCKED":
            raise ValueError("BLOCKED cannot be a terminal worker state")
        if new not in STATES:
            raise ValueError("unknown state %s" % new)
        with util.locked(self.lockfile):
            t = self.get(tid)
            if expect and t["state"] not in expect:
                raise RuntimeError("ticket %s is %s, expected one of %s" % (tid, t["state"], expect))
            t.update(fields)
            if new == "needs_human":
                validate_escalation(t)
            t["state"] = new
            t["updated"] = util.iso()
            t["history"].append({"at": t["updated"], "state": new, **{k: v for k, v in fields.items() if k == "reason"}})
            util.write_json(self._path(tid), t)
        return t

    def peek_next(self, allowed_lanes: set[str] | None = None) -> dict | None:
        """Oldest queued ticket in an allowed lane, without claiming it."""
        for t in sorted(self.by_state("queued"), key=lambda x: x["created"]):
            if allowed_lanes is not None and t["lane"] not in allowed_lanes:
                continue
            return t
        return None

    def requeue(self, tid: str, reason: str = "") -> dict:
        """Move a running ticket back to queued. The attempt count is kept."""
        with util.locked(self.lockfile):
            t = self.get(tid)
            if t["state"] != "running":
                raise RuntimeError("ticket %s is %s, only running work can be requeued" % (tid, t["state"]))
            t["state"] = "queued"
            t["updated"] = util.iso()
            t["history"].append({"at": t["updated"], "state": "queued", "reason": reason or "requeued"})
            util.write_json(self._path(tid), t)
            return t

    def preempt_lanes(self, lanes_cfg: dict, protect_lane: str) -> dict:
        """Atomically requeue running work on lanes below protect_lane and pause those lanes.

        Every victim is written, or none of them are. A failure restores the previous
        ticket bytes and removes any pause files this call created.
        """
        protect_pri = lane_priority(lanes_cfg, protect_lane)
        with util.locked(self.lockfile):
            victims = [t for t in self.by_state("running")
                       if t["lane"] != protect_lane and lane_priority(lanes_cfg, t["lane"]) < protect_pri]
            victims.sort(key=lambda t: t["id"])
            if not victims:
                return {"requeued": [], "paused": []}
            snapshots = []
            pending = []
            for t in victims:
                path = self._path(t["id"])
                snapshots.append((path, path.read_bytes()))
                nt = dict(t)
                nt["state"] = "queued"
                nt["updated"] = util.iso()
                hist = list(nt.get("history") or [])
                hist.append({"at": nt["updated"], "state": "queued",
                             "reason": "preempted for %s" % protect_lane})
                nt["history"] = hist
                pending.append((path, nt))
            paused_names = sorted({t["lane"] for t in victims})
            try:
                for path, nt in pending:
                    util.write_json(path, nt)
                self._write_pauses(paused_names, protect_lane)
            except Exception as e:
                for path, blob in snapshots:
                    path.write_bytes(blob)
                self._remove_pauses(paused_names)
                raise PreemptError("preemption rolled back: %s" % e) from e
            return {"requeued": [t["id"] for t in victims], "paused": paused_names}

    def _write_pauses(self, names: list[str], protect_lane: str) -> None:
        d = self.dir.parent / "lane_holds"
        d.mkdir(parents=True, exist_ok=True)
        for name in names:
            if name == protect_lane:
                continue
            (d / ("%s.paused" % name)).write_text("preempted for %s at %s\n" % (protect_lane, util.iso()))

    def _remove_pauses(self, names: list[str]) -> None:
        d = self.dir.parent / "lane_holds"
        for name in names:
            p = d / ("%s.paused" % name)
            if p.exists():
                p.unlink()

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
